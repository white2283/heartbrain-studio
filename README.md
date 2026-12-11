> [!IMPORTANT]
> **想直接使用？请点本页右侧的 Releases，在 Assets 下载以 `-win64.zip` 结尾的免安装包。** 右键选择「全部解压」，进入解压后的目录，双击 `HeartBrainStudio.exe`。绿色按钮 **Code → Download ZIP** 下载的是源代码；普通用户请选 Releases 里的 Windows 发行包。

# HeartBrain Studio · 心脑伴侣工作台

给自己的 QQ 小号配一个有记忆的聊天伙伴。你可以换模型、改口吻，让它在白名单群里适度接话，也可以从托盘随时暂停。工作台、会话抽屉和界面都在 Windows 10/11 x64 本机运行，云模型只通过你选择的渠道调用。

## 三分钟开箱

先让 NapCat 使用机器人小号登录。第一次接触 NapCat，可以照着下方的 Windows 图解式步骤配置；已有 OneBot v11 的朋友可直接打开工作台。[NapCat 连接手册](docs/NAPCAT_WINDOWS_GUIDE.md)

1. **连上小号。** 在向导填入 HTTP 服务端 `http://127.0.0.1:3000`、正向 WebSocket 服务端 `ws://127.0.0.1:3001`。两端如设置了访问令牌，请一并填写。点击连接测试，核对返回的小号昵称。
2. **绑定主人，挑选群聊。** 主人栏填平时使用的大号。读取小号的群列表后勾选想开启的群，也可手动填写。留空群白名单即可先试主人私聊。希望它回复普通好友时，另在「群控与保险箱」加入该好友。
3. **连上模型。** 默认推荐 DeepSeek，也可选择硅基流动、阿里云百炼、OpenRouter、Ollama 或自定义 OpenAI 兼容端点。填模型名和对应渠道密钥，发送测试对话。使用本地 Ollama 时先启动服务并下载所选模型。可选的硅基流动 Key 支持向量召回、纯文本模型的视觉接力和语音转写。留空也能用词法检索积累长期记忆。具备原生视觉能力的模型可直接看图。
4. **选一个声音。** 在阿獭、阿鱼、团子、小星中选一个，按喜好调整昵称或表达方式，再启动工作台。用大号给小号发一句「今天我开始学做面包了」。去「实时思维流」看这一轮是否送达、后台整理是否完成。

关闭窗口后可从任务栏通知区域找到托盘图标。右键可以打开界面、暂停或恢复回复、打开数据目录，或彻底退出。缺少 WebView2 时可通过默认浏览器使用同一套本地界面。

## 六个舱室

- **实时思维流** — 查看最近 240 轮的片段聚拢、媒体、召回、锚点、工具与出站回执，回看哪一步用了多久、为何静默。
- **仪表与统计** — 查看关系与活力、群聊余量、回复耗时与活跃时段。Token 账本可按计费结构、业务模块和模型对照。
- **记忆与书房** — 选择主人或好友的私聊抽屉，查看、修订或撤回记忆。主人书房展示阅读选题、来源和笔记。
- **灵魂与人设** — 编辑昵称、阅读兴趣、三条关系边界和场景语气示范。四张公共卡各有 19 个对比场景，可导入或导出 `.persona.json`。[人设卡手册](docs/PERSONA_GUIDE.md)
- **规则与限流** — 调整聚拢时间、群聊接话间隔、连续发言上限、休息时长和易重名唤醒词。
- **群控与保险箱** — 管理主人、好友白名单、活跃群与影子群、模型及媒体连接。可检查已配置渠道、备份数据库，或在本机启用局域网访问。

## 数据从哪里来，到哪里去

```mermaid
flowchart LR
    Q[QQ 小号 / NapCat] -->|正向 WS 事件| E[前台快环]
    D[Windows 窗口与托盘] --> C[本机控制台]
    C -->|人设、规则与连接| E
    E -->|当前会话| S[(当前主人 SQLite 主库)]
    E -->|对话、可选原生图片| M[所选聊天模型]
    E -->|可选图片、语音、向量| V[硅基流动]
    M --> E
    E -->|OneBot HTTP 回执| Q
    E -->|已送达回合| H[后台海马体]
    H --> S
    E -->|SSE 阶段事件| C
```

数据在程序同级的 `data/`。不同主人使用独立数据库，同一主人的所有私聊和群聊按会话标识分域。DPAPI 将连接配置和 API Key 加密到 `credentials.dat`，通常只能由原 Windows 用户在原机器上解密。聊天抽屉、阅读笔记和备份含本地明文内容；给朋友分享时请发原始发行压缩包，分享角色时只导出人设卡。主模型会收到当前会话需要的历史和记忆；配置多模态后，识图、听写或向量请求会使用对应服务。[存储与模型边界](docs/ARCHITECTURE.md) · [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

## 从源码运行与打包

在 Windows x64 安装 64 位 Python 3.12 和 Git。进入仓库根目录，在 PowerShell 运行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe desktop.py
```

退出应用后，使用同一个虚拟环境执行发布检查与构建：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts/audit_public_hygiene.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/build_windows_zip.py
.\.venv\Scripts\python.exe scripts/smoke_windows.py
```

发行目录为 `dist/HeartBrainStudio/`，本地 v1.0.0 包为 `release/HeartBrainStudio-v1.0.0-win64.zip`。将整个绿色目录一起分发。GitHub Actions 在 `windows-latest` 上构建；仓库维护者可推送 `v*` 标签或从 Actions 手动触发 Windows 发版。发布资产附 SHA256，下载后可用 PowerShell 的 `Get-FileHash -Algorithm SHA256 <压缩包路径>` 核对。

源代码要改品牌时请从 `companion/brand.py` 开始。新仓库只接受可审阅的公共文件；脱敏门禁同时核对 Git 索引和待提交源文件。

## 许可

项目源代码依 MIT 协议开放。发行包中的依赖各自沿用相应许可证。NapCat、QQ 和各模型服务须分别配置。[MIT License](LICENSE)
