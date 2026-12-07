"""兼容转发层：逻辑已迁入 stockagent.server.quant.strategies。"""

import sys as _sys
from ..server.quant import strategies as _impl

_sys.modules[__name__] = _impl
