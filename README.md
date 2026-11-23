# Draw to Explore 部署包

本目录是可以单独放进 GitHub 私有仓库的应用：Render 同时提供网页和 Python API，Supabase 保存研究数据及图片。包含三个示例：Number line、PH_007 并联电路/总电流、PH_029 牙医平面镜光路。参与者输入姓名进入，可以使用示例或上传自己的题目和作答图。

`runtime/` 是从主系统生成的固定副本。教学 prompt 和反馈控制逻辑保持原样，部署适配包括服务端分配会话 ID、浏览器自动保存和退出按钮。PH_007、PH_029 示例随包携带与其题干匹配的 sub-KC 清单。`runtime_manifest.json` 记录来源与部署文件哈希。研究主系统、模拟学生和历史实验没有被修改，也没有复制历史运行目录或 `.env`。

## 保存范围

| 表 | 内容 |
|---|---|
| `research.participants` | 独立的参与者 ID 和进入时填写的 `display_name` |
| `research.tasks` | 三个固定任务的题干、图片引用、原始图形和运行版本 |
| `research.sessions` | 参与者与题目关联、最新服务端完整状态、最新浏览器草稿 |
| `research.requests` | 每次反馈/修订/图片转换请求的完整输入、最终公开回复、失败/中断状态 |
| `research.messages` | 学生与 Tutor 的聊天内容；失败请求的学生输入也保留 |
| `research.submissions` | 正式提交的画布、解释、编辑历史和版本。实际评估时保存 Evaluation；当前作答图保存为私有文件并附上引用 |
| `research.learner_models` | 按姓名、题目及提交版本查询 Evaluation Agent 的结构化结果，可通过 `evaluation_call_id` 查看原始调用 |
| `research.events` | 开始/结束 revision、已保存的编辑事件、浏览器交互记录及时间 |
| `research.agent_calls` | 每次实际模型调用的角色、provider、模型、prompt、输入、schema、原始返回、parsed output、usage、耗时和错误 |
| `research.artifacts` | 内部 context、控制字段、规范化前后、验证记录、缓存来源、会话快照、流式预览等现有运行文件 |
| `research.files` | 私有图片的路径、类型、字节数和 SHA256 |
| `research.responses` | 初始学生作答或共享示例，关联任务和原图；正式修订仍在 submissions 中 |
| `research.knowledge_states` | Initial Assessment 来源和各版本实际采用的 KS |
| `research.knowledge_updates` | 每次 KT 的更新前状态、建议状态、uptake/验证结果和实际采用状态 |

2026-11-21 增加两个只读汇总视图：`research.interaction_timeline` 按会话展示每条聊天及关联的 Agent 输出/KS 更新，`research.transformations` 展示 Transformation 调用。旧表和现有后端写入方式保持兼容。`messages.learner_used_ks_id` 可明确绑定 Learner 生成回复时实际使用的知识状态；截图、revision 父版本和 Agent 触发 turn 也有独立关联字段。

**建表与接入是两个步骤。** 当前部署后端已经写入系统端聊天、提交和调用记录；新增的初始 response 关联、逐条聊天截图以及模拟 Learner/KT、其 KS 状态和 experiment/profile 字段仍需相应采集流程。真人 Feedback 的每次有效评估可在 `research.learner_models` 查看，模拟学习者的知识状态由 `knowledge_states` 和 `knowledge_updates` 表表示。

人名只写进 participants，由随机参与者 ID 关联会话。会话和提交通过 session ID 和 request ID 串联聊天、模型调用和私有文件。带 rubric 的 Evaluation 保存每个 sub-KC 和 checklist 项的状态及证据。旧记录中的有效 Evaluation 也会出现在视图中。没有重新评估的聊天和无变更修订不会生成新的 Learner Model 版本。若 Evaluation 成功而 Tutor 随后失败，仍可在 agent_calls 查看该次返回。`agent_calls.response` 在程序规范化/裁剪和 UI 展示之前保存，包含 SDK/API 实际返回的所有字段。Anthropic 返回同时保留其 native response。API 没有返回的隐藏推理无法采集；SDK 在返回 response 之前抛出的异常只能记录其暴露的错误信息，不能宣称取到了未暴露的响应。

固定示例复用已存在的 editable scene，不会每次重新调用 Transformation。新的上传才调用并归档 Transformation。没有实际调用的缓存命中保留缓存/来源记录，不伪造 Agent 调用。三个示例原有转换材料的可用性不同，预制 scene 不代表本次部署重新进行过转换。

图片 data URL 在入库时转换成 Supabase 私有文件引用，按内容哈希去重；从数据库恢复时还原。其余 JSON 保持完整字段。聊天、提交和 Agent 返回是不同记录，不会被后续 revision 覆盖。最新会话状态用于恢复，历史由 requests/submissions/artifacts 保留。

浏览器约每 2 秒保存一次变化后的草稿，显示保存状态；开始/结束 revision 和正式提交由服务端保存。未到达浏览器的完成回复可以从服务端重建。已同步的编辑事件保留，但**不是每个鼠标像素或每次按键的录像**；断电/关页前尚未同步的几秒草稿仍可能丢失。

## 1. 创建 Supabase

1. 创建账号、organization 和 project，保存数据库密码。为 Render 和 Supabase 选择接近的地区。
2. 在 **SQL Editor** 新建查询，粘贴本目录 **`supabase_setup.sql`** 的全文并执行。该文件包含旧版基础表及最新交互/KS 扩展，放在同一个事务中；新项目和从旧 `schema.sql` 升级的项目均可运行这一份。已经安装 `002_interaction_knowledge.sql` 的项目运行 `migrations/003_participant_names_learner_models.sql` 即可。迁移兼容已有记录。
3. 新建另一条查询执行 **`verify_database.sql`**。全新项目应列出 13 张表、3 个视图，`research-files` 的 public=false，anon/authenticated 对 research schema 的访问均为 false。
4. 打开 **Table Editor**，将 schema 下拉框从 `public` 切换为 **`research`**，即可看到这些表。新表暂时为空是正常现象；后端接通后才会写入数据。
5. 在 **Storage** 确认存在私有 bucket `research-files`。脚本已创建它；不要改成 public。
6. 在项目的 **Connect** 面板复制 **Session pooler** 连接串，通常端口为 `5432`。填写数据库密码，并加上 `?sslmode=require`。不要用 Transaction pooler/端口 `6543`，本应用的会话锁依赖 session connection。也可以用网络可达的 Direct connection。
7. 在项目 API 设置复制 Project URL 和 **service_role** key。它们稍后填进 Render 环境变量，不能填进网页 JS 或提交到 GitHub。

`supabase_setup.sql` 由 `schema.sql` 和按顺序执行的 `migrations/*.sql` 生成。以后修改这些源文件后，运行 `python3 build_database_setup.py` 重新生成。已安装基础表时也可以单独执行新增 migration。

数据表位于后端专用 `research` schema，已撤销浏览器 anon/authenticated 访问权限；Python 使用数据库连接并在每个会话操作上检查所有者。Storage 同样只由后端读写。姓名仅用于研究记录。参与者靠浏览器内的 HttpOnly 签名 cookie 继续作答，同名参与者各有独立身份。退出或清除 cookie 后，再次输入相同姓名将创建新身份；研究者仍可在 Supabase 查询旧记录。持有旧版匿名 cookie 的参与者首次填写姓名时可继续原会话。

参考：[Supabase 连接方式](https://supabase.com/docs/guides/database/connecting-to-postgres)、[私有文件权限](https://supabase.com/docs/guides/storage/buckets/fundamentals)。

## 2. 创建 GitHub 仓库

部署仓库只需本目录中的文件。仓库首次建立时，可用以下命令将目录上传到私有 GitHub 仓库：

```bash
git init
git add .
git commit -m "Prepare three-example research demo"
git branch -M main
git remote add origin https://github.com/YOUR_ACCOUNT/draw-to-explore-demo.git
git push -u origin main
```

先确认工作目录是 `deployment`，不要把整个研究文件夹初始化成这个部署仓库。`.gitignore` 排除了本地配置、虚拟环境和运行数据。提交内容应包含 `runtime/`，Render 不需要访问你电脑上的原始研究目录。

以后要把研究主系统的新代码同步到部署副本，在原研究项目根目录执行 `python3 deployment/prepare_runtime.py`（用安装了 openpyxl 的项目环境），重新跑部署测试，再在 `deployment` 仓库提交、推送。不要直接修改生成的 `runtime/`；教学代码应在原系统修改，部署适配保留在本目录。现有会话的运行版本已经单独入库。

## 3. 在 Render 创建服务

1. 注册/登录 Render，连接刚才的 GitHub 仓库。
2. 选择 **New → Blueprint**，使用仓库根目录的 `render.yaml`。该配置会创建一个 **Starter Python Web Service** 和 **1 GB persistent disk**；这些是付费资源，请在界面确认当前报价。保留单个实例、一个 Uvicorn worker。
3. 按提示填写以下变量。不要把密钥发到聊天里：

| Render 变量 | 值 |
|---|---|
| `DATABASE_URL` | 上一步的 Session pooler 连接串，含数据库密码 |
| `SUPABASE_URL` | Supabase Project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | 后端 service_role key |
| `OPENAI_API_KEY` | 现有 OpenAI API key |
| `APP_ORIGIN` | 可选。使用自定义域名时填写完整 HTTPS 地址，无末尾 `/` |
| `DEMO_ACCESS_CODE` | 可选。设置后，进入时需同时填写姓名和访问码 |

`COOKIE_SECRET` 由 Blueprint 自动生成，之后不要随意更换，否则已有浏览器身份会失效。`DATA_DIR=/var/data` 指向持久磁盘。`FEEDBACK_API_PROVIDER=openai` 和 `FEEDBACK_COST_MODE=budget` 沿用主系统现有模型配置；按需要显式设置 `TUTOR_MODEL`、`EVALUATION_MODEL`、`TRANSFORMATION_MODEL`，没有改成其他默认模型。

Web Service 默认使用 Render 提供的 `RENDER_EXTERNAL_URL` 校验表单和 API 来源。设置 `APP_ORIGIN` 可指定用于访问服务的自定义域名。

如果手动建立 Web Service：仓库根目录为本目录，Build command 为 `pip install -r requirements.txt`，Start command 为 `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1`，Health check 为 `/health`；同时手动建立 `/var/data` 持久磁盘并配置变量。

参考：[Render 部署 Python/FastAPI](https://render.com/docs/deploy-fastapi)、[持久磁盘](https://render.com/docs/disks)。

## 4. 上线后验证

1. 打开 Render URL，输入姓名进入。如配置了访问码，页面也会要求填写。下拉列表应有三个固定示例。
2. 分别做一次初始反馈、聊天、Begin a revision、修改并 Review changes。
3. 在 Supabase Table Editor 切换到 `research` schema，确认 participants 的 `display_name` 和 messages、submissions、agent_calls、artifacts 的 session/request 记录对应。
4. 在 learner_models 中确认首次评估和有效修订各有一行。用 `evaluation_call_id` 核对 agent_calls 中的原始返回和解析结果。
5. 等页面显示已保存后刷新，确认聊天和草稿恢复。再用隐私窗口打开，确认它创建独立身份且看不到前一个身份的记录。
6. 重启 Render 服务，确认恢复；可再上传图片测试 Transformation。新测试会产生实际模型费用。

## 本地检查与恢复边界

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt pytest
python -m pytest tests -q
cp .env.example .env
# 在本机编辑 .env。COOKIE_SECRET 可以用 python -c 'import secrets; print(secrets.token_hex(32))' 生成。
uvicorn main:app --host 127.0.0.1 --port 8765
```

实际运行需要先建好 Supabase schema 并填写 `.env`。本地设 `APP_ORIGIN=http://localhost:8765`、`COOKIE_SECURE=false`，访问时也使用 `localhost`。

Agent 输入先写数据库再调用模型；返回先写持久磁盘 journal，再写 Supabase。恢复 journal 只补存数据，不会自动重新调用模型。服务重启时，未确认结束的请求标为 interrupted；它可能已经产生费用，不能当作未调用。成功提交使用数据库事务保存会话、回复和提交快照；断线重试通过同一 request ID 复用完成结果。

Persistent disk 是应用级待同步区，不是完整备份；数据库及 Storage 文件仍需分别备份。多个 Render 实例共享磁盘的部署、每用户精确美元预算、完整管理导出后台不在此首版范围。当前访问码用于小规模演示；不要把访问码和付费模型入口无控制地公开。

请同时查看 `VALIDATION.md`，了解已完成的本地和线上检查。
