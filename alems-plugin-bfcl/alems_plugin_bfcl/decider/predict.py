"""
Recovery controller prediction at decision time. Standard library only.

One implementation: this module re-exports alems_ear._vendor.predict from alems-plugin-ear. It was
byte identical to that copy apart from this docstring when it was switched. The executor glue
(adapter, state) and the deciders built on it (ear, token_rule) stay in this plugin, because they
read a live agent run; change the decision logic only in alems-plugin-ear.
"""
from alems_ear._vendor import predict as _impl

# same objects, not copies: classes and functions are shared with the library (isinstance holds)
globals().update({k: v for k, v in vars(_impl).items() if not k.startswith("__")})
