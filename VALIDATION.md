# 本地验证记录

准备日期：2026-11-17。当前阶段是部署代码准备，未创建云端资源。

已完成：

- 在独立虚拟环境安装部署依赖；`requirements.txt` 固定本次使用的版本。
- `python -m pytest tests -q`：**12 项离线测试通过**。
- 测试使用实际反馈控制程序、模拟模型返回和内存存储替身，覆盖初次反馈、聊天、正式 revision、历史提交保留、服务端状态重载。
- 验证所有者隔离、访问码/签名 cookie、Origin 校验、私有文件引用拒绝、静态目录限制。
- 验证同一 request ID 重取完成结果时不再调用模型。
- 验证模型输入无法归档时不发起调用；模型返回后数据库失败时保留磁盘 journal，恢复只补存数据而不重复生成。
- 验证界面未展示的模拟原始返回字段完整保留、错误中的密钥脱敏、图片文件往返与去重。
- 验证上传流程调用 Transformation 并归档；不同参与者无法读取其任务结果。
- 验证草稿与已提交作答分离、编辑事件保存、旧草稿不会覆盖更新的草稿。
- 检查三个示例可读取、图片使用可移植相对路径，所有教学 prompt 与来源哈希一致。
- Python 编译检查和新前端脚本/适配后 app.js 的 JavaScript 语法检查通过。
- 本地 Uvicorn 测试服务及 Chrome 页面检查：数轴示例的题干、题图、作答图加载成功。未声称完成整套浏览器聊天/修订操作验证。

测试环境有一条 Starlette TestClient 对 httpx 的弃用提示，不影响本次断言；运行时 HTTP 客户端没有因此更换。

尚未验证，建好账号后需要执行 README 的上线检查：

- `schema.sql` 在真实 Supabase PostgreSQL 上执行，以及实际数据库事务/会话锁行为。
- Supabase Storage 的真实上传、读取、权限和网络中断恢复。离线测试使用 HTTP transport 替身。
- Render Blueprint、持久磁盘、HTTPS cookie、域名与重启恢复。
- 完整浏览器草稿自动保存、刷新恢复、两个浏览器身份同时使用的云端流程。
- 真实模型的返回格式、延迟、usage 和实际费用。此次没有付费模型调用。

研究主系统和历史输出未被修改；只新增独立部署目录。运行版本由 `runtime_manifest.json` 和每个 session 的 `runtime_manifest` 记录，Render 的 Git commit ID 也写入新会话。

## 2026-11-21：交互/KS 数据库结构扩展

新增 `migrations/002_interaction_knowledge.sql`、整合初始化脚本 `supabase_setup.sql` 和只读检查 `verify_database.sql`。保留现有表及写入字段，新增 responses、knowledge_states、knowledge_updates，补充消息/调用/截图/revision 关联，并提供 interaction_timeline、transformations 两个汇总视图。

使用 **PGlite 0.5.17 的隔离 PostgreSQL 引擎**执行实际 SQL（不是 SQL 文本匹配），`tests/check_database.mjs` 通过：新库创建、重复执行、13 表/2 视图计数、旧后端字段插入兼容、初始作答关联、逐条交互顺序、内部 Agent 字段保留、KT 建议与实际 KS 分离、跨会话 KS 外键拒绝、research schema 权限、私有 bucket、重复执行后已有行保留。

此检查模拟了 Supabase 的 anon/authenticated 角色和最小 storage.buckets 表，只验证本地 PostgreSQL 的 SQL、约束、视图与权限行为。它不能代替用户实际 Supabase 版本、Storage 服务、网络和凭据的验证。尚未向线上项目执行脚本。模拟学生日志的自动入库以及新增截图/response 关联还需接入；本次没有修改反馈/模拟学生 prompt 或运行程序，也没有产生模型调用和实验费用。

## 2026-11-23：姓名入口和 Evaluation 输出

- 部署测试 14 项通过，覆盖姓名表单、旧浏览器身份升级、同名隔离、退出、提交和修订的 Evaluation、当前画布图片及 rubric 恢复。研究主系统中与 Evaluation 图像及当前反馈合同有关的 18 项测试通过。
- 使用真实的 Python `Store` 和 PostgreSQL 协议连接本地隔离的 PGlite 引擎，模型和对象存储使用测试替身。测试确认姓名、8 条消息、3 次提交和 2 版带调用关联的 Learner Model 已入库；两次有效 Evaluation 均匹配 API 返回，未重新评估的修订没有新增版本。当前画布图片关联私有文件引用。
- 数据库脚本验证了初始化、重复执行和旧记录兼容。`research` 有 13 张表、3 个视图；`research.learner_models` 仅供研究端访问。

## 2026-12-01  50 人集中提交

- 29 项 Python 测试通过。50 个独立参与者并发提交两道预置题，全部完成反馈并写入各自的会话记录。峰值为 8 个同时处理的模型请求。当 50 个请求同时留在队列和工作线程中时，健康检查、新参与者登录和已有会话的草稿保存均成功。重复请求 ID 复用了同一结果。此测试使用本地数据库和模型替身。
- 本地 Uvicorn TCP 测试中，50 个并发 HTTP 流全部完成。关闭一个排队中的连接后，用原 request ID 重新连接，随后收到了该请求的完成结果。此测试使用替代反馈处理程序。
- 2 项 JavaScript 测试通过，覆盖排队与处理提示、重试 ID 和旧聊天重试兼容。
- 线上 Render、Supabase 和实际模型的并发延迟、限流情况与资源用量仍待验证。集中上传自定义图稿的峰值负载也需要单独验证。
