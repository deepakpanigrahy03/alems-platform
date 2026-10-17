"""alems-plugin-laya: client for the Laya decision service (wire contract laya_p_io 1.1.0).

Text rendering lives in alems_plugin_bfcl.laya_text (R6); this plugin only transports.
"""

from .client import EXPECTED_TEMPLATE, LayaClient, LayaUnavailable, model_name

__all__ = ["LayaClient", "LayaUnavailable", "model_name", "EXPECTED_TEMPLATE"]
__version__ = "0.2.0"
