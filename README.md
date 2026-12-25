# VCES VA 运控助手（AstrBot 插件）

基于 [AstrBot 插件开发规范](https://docs.astrbot.app/dev/star/plugin-new.html) 编写的模拟飞行 VA（虚拟中国东方航空 Virtual China Eastern Group）运控插件。

## 当前功能

- **实时飞行机组态势图（`/valive`）**：从 `https://sys.vmscesva.com/livemap` 背后的 phpVMS v7 ACARS 接口（`/api/acars`）实时拉取在线机组信息并渲染态势卡片；若图片渲染服务异常则自动降级为纯文本播报。
- **实时航班地图（`/flinfo <航班号>`）**：按航班号/呼号拉取实时飞机位置与 `/api/pireps/{id}/acars/geojson` 飞行轨迹，结合 Esri 地图瓦片渲染带红线航迹、机头朝向与底部遥测面板的实时航班地图。

## 安装与部署

1. 将本项目目录放入 AstrBot 插件目录，例如：
   ```bash
   AstrBot/data/plugins/astrbot_plugin_vces_ops/
   ```
2. 重启 AstrBot 或在 WebUI「插件」页重载插件（AstrBot 会自动安装 `requirements.txt` 中的依赖）。
3. 如需调整站点地址、超时、为后续功能填入 phpVMS `api_key`，或指定本地渲染端点 `t2i_endpoint`，可在 AstrBot WebUI 的插件配置页直接修改（由 `_conf_schema.json` 自动生成表单）。

### 搭配本地 `astrbot_plugin_t2i_service` 使用

本插件已适配 [astrbot_plugin_t2i_service](https://github.com/XTsat/astrbot_plugin_t2i_service)：

- 渲染结果通过 `return_url=False` 落盘为本地临时图片再由 AstrBot 上传发送，避免 `http://127.0.0.1:8999/...` 链接在 QQ 官方机器人、Telegram、Discord 或跨容器协议端无法访问；
- 不强制覆盖 `device_scale_factor`，直接沿用你在 `astrbot_plugin_t2i_service` 面板中设置的清晰度（默认 2.0 倍像素）与输出格式；
- 若已在 `astrbot_plugin_t2i_service` 开启「自动写入 AstrBot 文转图端点」，本插件 `t2i_endpoint` 保持留空即可；若未改全局端点，直接在本插件配置中填入 `http://127.0.0.1:8999/text2img`。

## 指令列表

| 指令 | 别名 | 说明 |
| --- | --- | --- |
| `/valive` | `/实时机组`、`/在线机组` | 查询当前实时在线飞行机组并渲染态势图片 |
| `/flinfo <航班号/呼号/机组号/注册号>` | `/航班地图`、`/航迹图`、`/实时地图` | 精确匹配航班号、呼号、机组号或飞机注册号并渲染实时地图与已飞航迹（未输入参数时提示「请输入航班号」） |

## 目录结构与功能扩展方式

```text
.
├── main.py                  # AstrBot Star 入口与指令路由（薄入口）
├── client.py                # 共享异步 phpVMS v7 HTTP 客户端（aiohttp）
├── features/
│   ├── live_flights.py      # 实时机组数据解析与模板上下文构建
│   └── live_map.py          # 实时航班地图投影、瓦片拉取与航迹渲染
├── templates/
│   ├── live_flights.html    # 实时机组态势图 Jinja2 HTML 模板
│   ├── live_map.html        # 实时航班地图 Jinja2 HTML 模板
│   └── logo.png             # 顶栏内置 VCES Logo
├── metadata.yaml            # AstrBot 插件元数据
├── _conf_schema.json        # AstrBot WebUI 插件配置定义
├── requirements.txt         # 第三方 Python 依赖
└── tests/
    └── test_live_flights.py # 解析、模板转义与客户端单元测试
```

后续扩展新的 VA 运控功能（如飞行员查询、PIREP 审核状态、机场 METAR/TAF、机队态势等）只需三步：

1. **接口层**：在 `client.py` 的 `PhpVmsClient` 中添加一个异步方法调用 `await self.get_json(...)`；
2. **业务与视图层**：在 `features/` 下新增功能模块（如需出图，在 `templates/` 下新增对应的 Jinja2 HTML 模板）；
3. **指令层**：在 `main.py` 的 `VcesOpsPlugin` 中新增一个 `@filter.command("...")` 方法调用该功能模块（如 `/vametar`、`/vapilot` 等）。
