"""兼容转发层：逻辑已迁入 stockagent.server.quant.expr。"""

import sys as _sys
from ..server.quant import expr as _impl

_sys.modules[__name__] = _impl
