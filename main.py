"""AstrBot plugin entry point for Virtual China Eastern Group (VCES) VA operations."""

from __future__ import annotations

import time

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .client import DEFAULT_BASE_URL, PhpVmsApiError, PhpVmsClient, normalize_base_url
from .features.live_flights import (
    RENDER_OPTIONS,
    fetch_live_flights_context,
    format_live_flights_text,
    load_live_flights_template,
)
from .features.live_map import (
    MAP_RENDER_OPTIONS,
    fetch_live_map_context,
    format_live_map_text,
    load_live_map_template,
)


class VcesOpsPlugin(Star):
    """VCES 模拟飞行 VA 运控插件。

    新增运控功能约定：
    1. 在 client.py 为 PhpVmsClient 增加对应异步接口方法；
    2. 在 features/ 下新增功能模块（如需出图，在 templates/ 下放 Jinja2 HTML 模板）；
    3. 在本类中通过 @filter.command(...) 注册新指令并调用功能模块。
    """

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config or {}

        base_url = str(self.config.get("base_url") or DEFAULT_BASE_URL)
        api_key = str(self.config.get("api_key") or "")
        raw_timeout = self.config.get("request_timeout", 15)
        try:
            timeout = max(1, int(raw_timeout))
        except (TypeError, ValueError):
            logger.warning("无效的 request_timeout 配置 %r，回退到默认值 15s", raw_timeout)
            timeout = 15

        try:
            self.client = PhpVmsClient(
                base_url=base_url,
                api_key=api_key,
                timeout=timeout,
            )
        except ValueError as exc:
            logger.warning("VA base_url 配置无效（%s），回退到默认地址 %s", exc, DEFAULT_BASE_URL)
            self.client = PhpVmsClient(
                base_url=DEFAULT_BASE_URL,
                api_key=api_key,
                timeout=timeout,
            )

        raw_t2i_endpoint = str(self.config.get("t2i_endpoint") or "").strip()
        if raw_t2i_endpoint:
            try:
                self.t2i_endpoint = normalize_base_url(raw_t2i_endpoint)
            except ValueError as exc:
                logger.warning("t2i_endpoint 配置无效（%s），回退为 AstrBot 全局文转图端点", exc)
                self.t2i_endpoint = ""
        else:
            self.t2i_endpoint = ""

    async def _render_template(
        self, tmpl: str, context: dict, options: dict | None = None
    ) -> str:
        render_opts = options or RENDER_OPTIONS
        # return_url=False downloads image bytes into an AstrBot temp file so local
        # 127.0.0.1 endpoints (e.g. astrbot_plugin_t2i_service) work across all platforms.
        if self.t2i_endpoint:
            return await self.context.html_renderer.render_custom_template(
                tmpl,
                context,
                return_url=False,
                options=render_opts,
                endpoint=self.t2i_endpoint,
            )
        return await self.html_render(
            tmpl,
            context,
            return_url=False,
            options=render_opts,
        )

    @filter.command("valive", alias={"实时机组", "在线机组"})
    async def valive(self, event: AstrMessageEvent):
        """查询当前实时在线 VA 飞行机组并渲染态势图片"""
        try:
            context = await fetch_live_flights_context(self.client)
        except PhpVmsApiError as exc:
            logger.warning("获取 VCES 实时航班失败: %s", exc)
            yield event.plain_result(f"获取实时飞行机组信息失败：{exc}")
            return
        except Exception as exc:
            logger.exception("处理 VCES 实时航班数据时出现未预期异常")
            yield event.plain_result(f"获取实时飞行机组信息时发生异常：{exc}")
            return

        try:
            image_path = await self._render_template(load_live_flights_template(), context)
            yield event.image_result(image_path)
        except Exception:
            logger.exception("渲染 VCES 实时航班图片失败，回退为纯文本输出")
            yield event.plain_result(format_live_flights_text(context))

    @filter.command("flinfo", alias={"航班地图", "航迹图", "实时地图"})
    async def flinfo(self, event: AstrMessageEvent, query: str = ""):
        """按航班号/呼号渲染 VA 实时航班地图与航迹"""
        flight_query = query.strip()
        if not flight_query:
            yield event.plain_result("请输入航班号")
            return

        t0 = time.perf_counter()
        try:
            context, notice = await fetch_live_map_context(self.client, query=flight_query)
        except PhpVmsApiError as exc:
            logger.warning("获取 VCES 实时地图数据失败: %s", exc)
            yield event.plain_result(f"获取实时航班地图数据失败：{exc}")
            return
        except Exception as exc:
            logger.exception("处理 VCES 实时地图数据时出现未预期异常")
            yield event.plain_result(f"获取实时航班地图数据时发生异常：{exc}")
            return

        if context is None:
            yield event.plain_result(notice)
            return

        t1 = time.perf_counter()
        try:
            image_path = await self._render_template(
                load_live_map_template(), context, options=MAP_RENDER_OPTIONS
            )
            logger.info(
                "[vces] /flinfo %s 耗时：数据+底图 %.2fs，渲染 %.2fs",
                flight_query,
                t1 - t0,
                time.perf_counter() - t1,
            )
            yield event.image_result(image_path)
        except Exception:
            logger.exception("渲染 VCES 实时航班地图失败，回退为纯文本输出")
            yield event.plain_result(format_live_map_text(context))

    async def terminate(self) -> None:
        """插件卸载或重载时释放 HTTP 会话资源。"""
        await self.client.close()
