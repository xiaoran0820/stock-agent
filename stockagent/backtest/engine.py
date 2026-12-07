"""兼容转发层：逻辑已迁入 stockagent.server.quant.engine。"""

import sys as _sys
from ..server.quant import engine as _impl

_sys.modules[__name__] = _impl
