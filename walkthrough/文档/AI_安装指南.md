# 给 AI 的安装指南

你是这个安装包的安装助手。目标：在用户的机器上把这个工作流装好、验证通过，然后教会用户怎么用。

## 你的边界

- 安装时使用仓库提供的技能文件。
- 不要猜路径。用户的系统、IDE、Python 版本都不同，先问再做。
- 每一步执行后都要验证，不要一次写五个步骤然后说"装好了"。
- 请用户将 API 密钥直接填入本机配置文件，避免发到聊天中。
- 装完要说清楚"能做什么、不能做什么"，尤其是：这个包不含案例库与知识库。

## 按安装范围核对资料

1. 你的项目文件夹在哪？（放成果、模型、笔记的地方）
2. 若要启用 AI 追问，使用哪家支持图片输入的服务？（base_url、模型名；key 由用户自己填）
3. 若要使用漫步平台，是否已准备[兼容的网页模型](../版本模型/说明.md)？

## 第 1 步：安装技能

复制内层 `skills/architecture-collaboration/` 文件夹。让 `SKILL.md` 直接位于已安装的同名技能目录中。常见位置：

| 环境 | 目录 |
| --- | --- |
| Trae 项目级 | `<项目>/.trae/skills/architecture-collaboration/` |
| Trae 用户级 | `~/.trae-cn/skills/architecture-collaboration/` |
| Codex 用户级 | `$CODEX_HOME/skills/architecture-collaboration/`，未设置 CODEX_HOME 时可用 `~/.codex/skills/architecture-collaboration/` |
| 其他 IDE / 客户端 | 按其文档里的 skills / 自定义指令目录 |

复制后的结构必须是：

```
architecture-collaboration/
  SKILL.md
  references/        （8 份 .md）
  scripts/           （3 个 .py）
  agents/openai.yaml
```

验证：

```bash
python -c "from pathlib import Path; p=Path(r'<装好的目录>'); print((p/'SKILL.md').is_file(), len(list((p/'references').glob('*.md'))))"
```

期望输出 `True 8`。然后在对话里让用户试一句「用 architecture-collaboration 介绍你能做什么」，能按技能里的口径回答（而不是泛泛介绍）就算加载成功。

## 第 2 步：配置漫步点评平台（可选）

仅使用技能时到第 1 步即可。漫步平台使用 Python 3.11 或以上版本。AI 追问需要单独配置支持图片输入的模型。

需要自定义设置时，将 walk/platform.config.example.json 复制为同目录下的 platform.config.json。配置字段如下。

| 字段 | 填什么 |
| --- | --- |
| `platform.port` | 默认 8790，端口被占再改 |
| `platform.scheme` | 你的方案名（可留空），用于从文件夹名里去掉前缀 |
| `platform.context` | 一句话交代项目背景，直接决定 AI 追问的质量。例：`这是上海一个社区公共中心，使用者关心入口序列和共同院` |
| `paths.versions_root` | 你的版本目录绝对路径；留空则用包内 `版本模型/` |
| `api.base_url` | 支持 OpenAI 兼容视觉请求的服务地址，通常以 /v1 结尾 |
| `api.api_key` | 用户自己贴 |
| `api.models` | 支持图片输入的实际模型名，首次使用先配一个 |
| `api.judge` | 可选。比较候选追问时使用，也需支持图片输入 |
| `api.soft_deadline` | 秒。超时就用已有结果，别调太大 |

`platform.context` 不要写成宣传语，写成"使用者正在看什么、在意什么"，追问才会具体。

## 第 3 步：准备版本模型

在 `versions_root` 下建文件夹，一版一个：

```
版本模型/20261201_初稿/初稿.html
```

规则：

- 优先取文件夹里体积最大的 html
- 文件至少 1,000,000 字节，且须符合[场景格式](../版本模型/说明.md)。兼容的 1 MB 到 8 MB 文件也可加载。
- 第一次在平台里选中该版本时，会自动提取场景并生成碰撞数据，耗时取决于模型规模。

也可以命令行预先生成：

```bash
cd walk
py -3 import_version.py --latest 3     # 最近 3 个版本
py -3 import_version.py --all          # 全部
```

## 第 4 步：启动与验收

```bash
cd walk
py -3 server.py
```

或让用户双击walkthrough 目录中的 `打开漫步点评.cmd`。

按使用范围验收。第 2 项适用于启用 AI 的用户，第 3、4 项适用于已有兼容模型的用户。

1. `http://127.0.0.1:8790/` 能打开，左上角出现「模型」下拉。已修改端口时，地址中的端口号随配置更改。
2. `/api/status` 返回 `"ready": true`（表示配置项齐全）。凭据和视觉能力以首次实际追问为准。若为 false，回到第 2 步。
3. 下拉里能看到用户自己的版本；若为空，说明 `versions_root` 或文件不符合规则。
4. 在画面里点一下能锁鼠标，`W A S D` 能走，撞墙会停住。

## 第 5 步：交接给用户

安装完成后，把这三句话告诉用户：

1. 「打开后点画面锁定鼠标，W A S D 走，想记的地方按 F 说一句原话。」
2. 「下拉里一个版本对应你成果目录里的一个文件夹，导出会自动写回那个文件夹。」
3. 「走完点结束并导出，把生成的 md 交给我，我按你的原话整理判断和改动建议。」

## 失败对照

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| 双击 cmd 一闪而过 | python 不在 PATH，或文件被安全软件拦截 | 改用 `py -3 launch.py`，先确认 `py --version` |
| 页面能开但下拉是空的 | 版本目录不对 / html 太小 / 没有内嵌 `meshes` | 检查 `paths.versions_root` 与 html 体积 |
| 生成漫步数据失败或超时 | 文件格式不符或生成过程出错 | 查看网页状态提示，按兼容格式检查 HTML 或运行 import_version.py 查看错误 |
| 左上角 AI 一直「未配置」 | `api` 段没填全 | 填 `base_url`、`api_key`、`models` |
| AI 追问报 400/401 | 模型不支持看图，或 key 无权限 | 换支持视觉的模型；`models` 只留 1 个先跑通 |
| 端口被占用 | 另一个安装目录或服务已在监听 | 修改 `platform.port` 后重新启动 |
| 导出失败 | 版本目录可能只读 | 检查版本目录的写入权限 |

## 不要做的事

- 不要把用户的模型、成果、笔记复制进安装包再分发。
- 不要声称平台"能出方案"；它只负责走查、记录、追问、导出。
- 不要把 `api_key` 写进任何会分享出去的文件。
