#!/bin/bash
# A-LEMS Universal Permission Fixer
# Run ONCE with sudo and everything is fixed forever

set -e

echo "================================================================="
echo "A-LEMS Universal Permission Fixer"
echo "================================================================="

# ============================================================================
# DETECT SYSTEM
# ============================================================================
if [ -f /etc/os-release ]; then
    . /etc/os-release
    DISTRO=$ID
else
    DISTRO="unknown"
fi

# ============================================================================
# DARWIN (macOS) BRANCH — separate permission model, exits early.
# Placed BEFORE the lscpu call below, lscpu does not exist on macOS.
# Everything below this block (RAPL, MSR, udev, systemd, setcap, turbostat,
# perf_event) is Linux-only and does not apply on macOS.
# ============================================================================
if [ "$(uname -s)" = "Darwin" ]; then
    echo -e "\nDetected macOS. Linux-specific steps do not apply, skipped."
    echo -e "\n[1/1] Granting non-interactive powermetrics access..."

    POWERMETRICS_PATH="$(command -v powermetrics || echo /usr/bin/powermetrics)"
    SUDOERS_FILE="/etc/sudoers.d/alems_powermetrics"
    # whoami reports 'root' here because this script itself is invoked with
    # sudo (per the install guide's own instruction), not the real user.
    # SUDO_USER is set by sudo to the actual invoking account.
    CURRENT_USER="${SUDO_USER:-$(whoami)}"
    RULE="$CURRENT_USER ALL=(root) NOPASSWD: $POWERMETRICS_PATH"

    TMP_FILE="$(mktemp)"
    echo "$RULE" > "$TMP_FILE"

    if sudo visudo -c -f "$TMP_FILE"; then
        sudo cp "$TMP_FILE" "$SUDOERS_FILE"
        sudo chmod 0440 "$SUDOERS_FILE"
        rm -f "$TMP_FILE"
        echo "  ✅ Sudoers rule installed at $SUDOERS_FILE"
    else
        rm -f "$TMP_FILE"
        echo "  ❌ Generated sudoers rule failed validation, nothing was installed."
        exit 1
    fi

    if sudo -n powermetrics --samplers cpu_power -n 1 -i 100 > /dev/null 2>&1; then
        echo "  ✅ powermetrics runs without a password prompt."

    # --- Apple Silicon PMU counter reader ---
    KPERF_HELPER="/usr/local/bin/alems_kperf_reader"
    if [ -f "$KPERF_HELPER" ]; then
        echo "%admin ALL=(root) NOPASSWD: $KPERF_HELPER" \
            | sudo tee /etc/sudoers.d/alems_kperf > /dev/null
        sudo chmod 0440 /etc/sudoers.d/alems_kperf
        echo "  ✅ kperf_reader sudoers rule installed"
    else
        echo "  ⚠️  kperf_reader not yet installed at $KPERF_HELPER (build first)"
    fi
    else
        echo "  ⚠️ Verification failed, check $SUDOERS_FILE"
        exit 1
    fi

    echo -e "\n================================================================="
    echo "✅ PERMISSIONS FIXED (macOS)!"
    echo "================================================================="
    echo ""
    echo "Next, run detection:"
    echo "  python3 scripts/detect_hardware.py --verbose"
    echo "================================================================="
    exit 0
fi

CPU_VENDOR=$(lscpu | grep "Vendor ID" | awk '{print $3}' 2>/dev/null || echo "unknown")

# ============================================================================
# 1. RAPL PERMISSIONS (Intel only)
# ============================================================================
echo -e "\n[1/4] Fixing RAPL permissions..."

if [ -d "/sys/class/powercap" ] && ls /sys/class/powercap/intel-rapl* 1> /dev/null 2>&1; then
    cat > /tmp/rapl-permissions.service << 'EOF'
[Unit]
Description=A-LEMS RAPL Permission Fix
After=sysinit.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'chmod 0755 /sys/class/powercap/intel-rapl* 2>/dev/null; chmod 0755 /sys/devices/virtual/powercap/intel-rapl* 2>/dev/null; chmod 0444 /sys/class/powercap/intel-rapl*/energy_uj 2>/dev/null; chmod 0444 /sys/devices/virtual/powercap/intel-rapl/*/energy_uj 2>/dev/null'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
    sudo mv /tmp/rapl-permissions.service /etc/systemd/system/
    sudo systemctl enable rapl-permissions.service
    sudo systemctl start rapl-permissions.service
    echo "  ✅ RAPL systemd service created"
else
    echo "  ⚠️ RAPL not available, skipping"
fi

# ============================================================================
# 1.5 UNCORE FREQUENCY PERMISSIONS - NEW SECTION ADDED
# ============================================================================
# Why: The current_freq_khz file shows the live ring bus frequency, but is
#      typically root-readable only (Issue #3). Making it world-readable allows
#      A-LEMS to read it without sudo.
#      Using hw_config.json ensures we fix the EXACT paths for this system.
echo -e "\n[1.5/4] Fixing uncore frequency permissions..."

# Check if jq is installed (needed to parse JSON config)
if ! command -v jq &> /dev/null; then
    echo "  ⚠️ jq not found. Installing..."
    sudo apt-get update && sudo apt-get install -y jq
fi

# Read paths from config if available
if [ -f "config/hw_config.json" ]; then
    echo "  Reading paths from config/hw_config.json..."
    
    # Get absolute path to config for systemd service
    CONFIG_ABS_PATH=$(realpath config/hw_config.json 2>/dev/null || echo "$(pwd)/config/hw_config.json")
    
    # Extract all sysfs_paths values using jq
    # The '?' handles missing keys gracefully
    paths=$(jq -r '.ring_bus.sysfs_paths[]?' config/hw_config.json 2>/dev/null)
    
    if [ -n "$paths" ]; then
        echo "$paths" | while read path; do
            if [ -n "$path" ] && [ -e "$path" ]; then
                # Check current permissions
                current_perms=$(stat -c "%a" "$path" 2>/dev/null)
                if [ "$current_perms" != "644" ]; then
                    echo "    Fixing: $path (was $current_perms)"
                    sudo chmod 0644 "$path"
                else
                    echo "    ✅ Already correct: $path"
                fi
            fi
        done
        
        # Also find and fix any other freq files in the same directories
        # This catches any related files that might need similar permissions
        dirs=$(jq -r '.ring_bus.sysfs_paths[]?' config/hw_config.json 2>/dev/null | xargs -n1 dirname | sort -u)
        echo "$dirs" | while read dir; do
            if [ -n "$dir" ] && [ -d "$dir" ]; then
                for freq_file in "$dir"/*freq*; do
                    if [ -f "$freq_file" ]; then
                        current_perms=$(stat -c "%a" "$freq_file" 2>/dev/null)
                        if [ "$current_perms" != "644" ]; then
                            echo "    Fixing related: $freq_file"
                            sudo chmod 0644 "$freq_file"
                        fi
                    fi
                done
            fi
        done
        
        echo "  ✅ Uncore frequency permissions fixed from config"
        
        # Create systemd service to persist across reboots
        # This ensures permissions are reapplied every time the system starts
        cat > /tmp/uncore-permissions.service << EOF
[Unit]
Description=A-LEMS Uncore Frequency Permission Fix
After=sysinit.target

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'CONFIG_PATH="$CONFIG_ABS_PATH"; if [ -f "\$CONFIG_PATH" ] && command -v jq &> /dev/null; then paths=\$(jq -r ".ring_bus.sysfs_paths[]?" "\$CONFIG_PATH" 2>/dev/null); echo "\$paths" | while read path; do if [ -n "\$path" ] && [ -e "\$path" ]; then chmod 0644 "\$path"; fi; done; fi'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
        sudo mv /tmp/uncore-permissions.service /etc/systemd/system/
        sudo systemctl enable uncore-permissions.service
        sudo systemctl start uncore-permissions.service
        echo "  ✅ Uncore frequency systemd service created"
        
    else
        echo "  ⚠️ No sysfs_paths found in ring_bus section of config"
        echo "  Run hardware detection again to populate paths"
    fi
else
    echo "  ⚠️ config/hw_config.json not found"
    echo "  Run detection first: sudo python scripts/detect_hardware.py --output config/hw_config.json --merge"
fi

# ============================================================================
# 2. MSR PERMISSIONS
# ============================================================================
echo -e "\n[2/4] Fixing MSR permissions..."

# Create group
sudo groupadd -f a-lems
# Use SUDO_USER (the real invoking user) not $USER (which is root when run with sudo)
REAL_USER="${SUDO_USER:-$USER}"
sudo usermod -a -G a-lems "$REAL_USER"
echo "  ✅ Group 'a-lems' ensured for user: $REAL_USER"

# Create udev rule
echo 'KERNEL=="msr", GROUP="a-lems", MODE="0440"' | sudo tee /etc/udev/rules.d/99-msr-permissions.rules > /dev/null
echo "  ✅ Udev rule created"

# Apply to existing MSR devices
for cpu in /dev/cpu/*/msr; do
    if [ -e "$cpu" ]; then
        sudo chmod 440 $cpu
        sudo chown root:a-lems $cpu
    fi
done
echo "  ✅ Permissions applied to existing MSR devices"

# Reload udev
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=msr 2>/dev/null || true
echo "  ✅ Udev rules reloaded"

# ============================================================================
# CRITICAL: Set capabilities for rdmsr tool
# ============================================================================
if command -v rdmsr &> /dev/null; then
    sudo setcap cap_sys_rawio=ep $(which rdmsr)
    echo "  ✅ rdmsr capabilities set"
else
    echo "  ⚠️ rdmsr not found, install with: sudo apt install msr-tools"
fi

# Also set for turbostat if needed
if command -v turbostat &> /dev/null; then
    sudo setcap cap_sys_rawio=ep $(which turbostat) 2>/dev/null || true
    echo "  ✅ turbostat capabilities set"
fi

# ============================================================================
# 3. PERF_EVENT
# ============================================================================
# ----------------------------------------------------------------------------
# Firmware fingerprint (firmware_fingerprint_v1): allow only `dmidecode -t 45`
# (read only firmware inventory) without a password, so runs record SoC, EC,
# PD and TPM firmware on GB10. Without it those fields are stored as unavailable.
# ----------------------------------------------------------------------------
echo -e "\n[2.9/4] Allowing read only firmware inventory (dmidecode -t 45)..."
DMIDECODE_PATH="$(command -v dmidecode || echo /usr/sbin/dmidecode)"
FW_USER="${SUDO_USER:-$USER}"
# one group rule per machine: new users only need to join the group
getent group alems > /dev/null || groupadd alems
usermod -aG alems "$FW_USER"
echo "%alems ALL=(root) NOPASSWD: $DMIDECODE_PATH -t 45" > /tmp/alems_dmidecode.$$
if visudo -cf /tmp/alems_dmidecode.$$ > /dev/null 2>&1; then
    install -m 0440 /tmp/alems_dmidecode.$$ /etc/sudoers.d/alems_dmidecode
    echo "  ✅ dmidecode -t 45 allowed for group alems ($FW_USER added; other users: sudo usermod -aG alems <user>, then log in again)"
else
    echo "  ⚠️  sudoers rule failed validation; firmware type 45 fields stay unavailable"
fi
rm -f /tmp/alems_dmidecode.$$

echo -e "\n[3/4] Fixing perf_event permissions..."

echo 'kernel.perf_event_paranoid = -1' | sudo tee /etc/sysctl.d/99-a-lems.conf > /dev/null
sudo sysctl -p /etc/sysctl.d/99-a-lems.conf > /dev/null
echo "  ✅ perf_event_paranoid set to -1"

# ============================================================================
# 4. TURBOSTAT
# ============================================================================
echo -e "\n[4/4] Setting turbostat capabilities on REAL binary..."

# Always resolve via running kernel — never from hw_config.json.
# hw_config.json real_binary is stale after kernel upgrade (Bug 5).
KERNEL=$(uname -r)
REAL_TURBOSTAT=""
if [ -f "/usr/lib/linux-tools/$KERNEL/turbostat" ]; then
    REAL_TURBOSTAT="/usr/lib/linux-tools/$KERNEL/turbostat"
else
    WRAPPER=$(which turbostat 2>/dev/null)
    if [ -L "$WRAPPER" ]; then
        REAL_TURBOSTAT=$(readlink -f "$WRAPPER")
    fi
fi

if [ -n "$REAL_TURBOSTAT" ] && [ -f "$REAL_TURBOSTAT" ]; then
    echo "  Found real turbostat at: $REAL_TURBOSTAT"
    sudo setcap cap_sys_rawio=ep "$REAL_TURBOSTAT" 2>/dev/null
    if [ $? -eq 0 ]; then
        echo "  ✅ turbostat capabilities set on REAL binary"
    else
        echo "  ⚠️ Could not set capabilities"
    fi
else
    echo "  ⚠️ Could not find real turbostat binary"
fi

# Create systemd service — sets capabilities on boot after kernel upgrade.
# Same pattern as rapl-permissions.service — root sets once, runs forever.
# No password needed after initial fix_permissions.sh run.
cat > /tmp/alems-turbostat-caps.service << 'SVCEOF'
[Unit]
Description=A-LEMS Turbostat Capabilities Fix
After=sysinit.target

[Service]
Type=oneshot
ExecStart=/bin/bash -c '\
  KERNEL=$(uname -r); \
  REAL=$(find /usr/lib/linux-tools/$KERNEL -name turbostat 2>/dev/null | head -1); \
  if [ -z "$REAL" ]; then REAL=$(which turbostat 2>/dev/null); fi; \
  if [ -n "$REAL" ] && [ -f "$REAL" ]; then \
    setcap cap_sys_rawio=ep "$REAL" && \
    echo "alems-turbostat-caps: setcap OK on $REAL"; \
  else \
    echo "alems-turbostat-caps: turbostat not found"; \
  fi'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
SVCEOF
sudo mv /tmp/alems-turbostat-caps.service /etc/systemd/system/
sudo systemctl enable alems-turbostat-caps.service
sudo systemctl start alems-turbostat-caps.service
echo "  ✅ turbostat capabilities systemd service created — survives kernel upgrades"

# ============================================================================
# 2.5 MSR HELPER BINARY - COMPILE AND SET SUID
# ============================================================================
echo -e "\n[2.5/4] Compiling MSR helper binary..."

MSR_DIR="core/msr_helper"
MSR_HELPER="$MSR_DIR/msr_read"

    
    # Check if source exists
    if [ -f "$MSR_DIR/msr_read.c" ]; then
        cd "$MSR_DIR"
        make clean 2>/dev/null || true   # Remove old binary
        make 2>/dev/null || gcc -o msr_read msr_read.c
        cd - > /dev/null
        echo "  ✅ MSR helper compiled"
        # Verify
        ls -la "$MSR_HELPER"
    else
        echo "  ❌ MSR source not found at $MSR_DIR/msr_read.c"
        echo "  Please restore the source file from git or backup"
        exit 1
    fi


# Verify binary exists
if [ -f "$MSR_HELPER" ]; then
    echo "  ✅ Binary found at $MSR_HELPER"
else
    echo "  ❌ Failed to compile MSR helper"
    exit 1
fi

# ============================================================================
# 2.6 MSR HELPER BINARY - SET SUID
# ============================================================================
echo -e "\n[2.6/4] Setting SUID on MSR helper binary..."

if [ -f "$MSR_HELPER" ]; then
    sudo chown root:root "$MSR_HELPER"
    sudo chmod u+s "$MSR_HELPER"
    echo "  ✅ SUID set on $MSR_HELPER"
    
    # Verify
    ls -la "$MSR_HELPER"
else
    echo "  ⚠️ MSR helper not found at $MSR_HELPER"
fi


# ============================================================================
# FINAL MESSAGE
# ============================================================================
echo -e "\n================================================================="
echo "✅ PERMISSIONS FIXED!"
echo "================================================================="
echo ""
echo "⚠️  IMPORTANT: Log out and log back in NOW!"
echo ""
echo "After logging back in, run detection:"
echo "  python scripts/detect_hardware.py --output config/hw_config.json --merge --verbose"
echo "================================================================="