"""业务路由汇总：资源路由、桩号切段路由与投递路由由入口统一注册。"""
from __future__ import annotations

from app.routers import resource, split

ROUTERS = [split, resource]
