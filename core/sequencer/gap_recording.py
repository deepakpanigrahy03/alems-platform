"""
Recording of the time between thermal sessions of a sequence plan (profile sequence_gap).

Switched on by the plan key record_between_sessions: true. After each step, if no recording is open, a gap
recording opens; before a `profile` step it closes (the session opens its own); it closes when dispatch ends.
Settings for the gap recording come from the plan key between_sessions_recording (cool-down is never used).
"""
import hashlib
import logging

logger = logging.getLogger(__name__)

GAP_PROFILE = "sequence_gap"
GAP_PROFILE_SHA = hashlib.sha256(GAP_PROFILE.encode()).hexdigest()   # te_session.profile_sha256 is NOT NULL
OWN_RECORDING_KINDS = ("profile", "thermal_session")             # steps that open their own recording


class GapRecorder:
    def __init__(self, plan, sequence_session_id, opener=None, active=None):
        self.on = bool((plan or {}).get("record_between_sessions"))
        self.sid = sequence_session_id
        settings = dict((plan or {}).get("between_sessions_recording") or {})
        settings.pop("cooldown", None)
        self.settings = settings
        self.rec = None
        self.opened = 0
        self._opener = opener
        self._active = active

    def _get_active(self):
        if self._active is not None:
            return self._active()
        from core.recording import hook
        return hook.get_active()

    def _open_recording(self):
        if self._opener is not None:
            return self._opener(self.settings)
        from core.recording.session import open_recording
        return open_recording(pre_window_s=0.0, cooldown_max_s=0.0, settings=self.settings)

    def before_step(self, step):
        """Close the gap recording before a step that opens its own recording (a thermal session)."""
        if self.rec is not None and (step.get("kind") in OWN_RECORDING_KINDS
                                     or "profile" in (step.get("params") or {})):
            self.close()

    def after_step(self):
        """Open a gap recording when none is open (a session just closed its own)."""
        if self.rec is not None and getattr(self.rec, "_closed", False):
            self.rec = None                 # closed by the next session's open_recording (hand-over)
        if not self.on or self.rec is not None or self._get_active() is not None:
            return
        try:
            rec = self._open_recording()
            try:
                rec.record_plan(GAP_PROFILE, GAP_PROFILE_SHA, "none", {"sequence_session_id": self.sid})
            except Exception as exc:        # the samples still count; the label is what failed
                logger.warning("sequence gap: plan label not written: %s", exc)
            rec.is_sequence_gap = True
            self.rec = rec
            self.opened += 1
            logger.info("sequence gap recording opened (session %s)", getattr(rec, "session_id", None))
        except Exception as exc:            # never stops the sequence
            logger.warning("sequence gap: recording not opened: %s", exc)

    def close(self):
        rec, self.rec = self.rec, None
        if rec is None:
            return
        try:
            closer = getattr(rec, "close_and_cleanup", None) or rec.close
            closer()
            logger.info("sequence gap recording closed (session %s)", getattr(rec, "session_id", None))
        except Exception as exc:
            logger.warning("sequence gap: close failed: %s", exc)
