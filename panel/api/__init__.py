"""HTTP 路由表：GET/POST 各自独立模块，app.py 只做分发。"""
from .get_routes import PREFIXES as GET_PREFIXES  # noqa: F401
from .get_routes import ROUTES as GET_ROUTES  # noqa: F401
from .post_routes import ROUTES as POST_ROUTES  # noqa: F401
