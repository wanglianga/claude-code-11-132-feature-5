# 条件登记表设计与填写平台

业务人员自行设计一份**会随答案变化的登记表**：填写者改动前面的选项后，后面不再适用的答案不会继续生效。
React + TypeScript 前端、FastAPI 后端、PostgreSQL 存储，自带虚构登记样例、本地账号与提交列表，**不连接任何外部政务系统**。

---

## 1. 功能与语义（实现要点）

### 字段与条件
- 字段类型：`text` 文本、`boolean` 布尔、`single_select` 单选、`decimal` 十进制定点数（声明 `scale` 小数位）。
- 每个字段有**稳定身份 `id`**（发布后不可改语义）、顺序 `position`、类型、`required`、显示条件 `condition`。
- 条件表达式只允许：`equals` 相等、`num` 数值大小（`lt/le/gt/ge`）、`isEmpty` 为空、`and/or/not`。**不执行任何脚本**。
- `condition = null` 表示始终显示。

### 显示状态计算
- 依赖图按**拓扑顺序**求值：字段只在它引用的字段求值之后才计算。排序键为 `(position, id)`，前端与后端一致。
- 被隐藏字段**视为空值**参与下游条件：`isEmpty(隐藏字段)` 为真，`equals` / `num` 与该字段比较为假。
- 被隐藏字段**不进入当前有效答案集合**，**不触发必填校验**。

### 空值语义（关键）
- **空 ≠ 0 ≠ false ≠ ""**。空（未填写 / 隐藏）是一个独立状态。
- 仅 `isEmpty` 对空成立；`equals`、`num` 遇空一律为 `false`（`and`/`or`/`not` 照常组合）。
- 隐藏前的输入可暂存在本机（localStorage），重新显示时可一键恢复；但**服务端正式提交只接受提交当时显示且通过校验的字段**。

### 数值闭区间校验（本迭代新增）
- 十进制字段可声明**闭区间** `bounds`（`{"min": "...", "max": "..."}`，或字段级 `min`/`max`），两端可选。
- 按**精确定点**比较（整数 minor units），不看二进制浮点。
- **仅对当前显示的字段校验**：隐藏字段即便带超界值也不检验（`ignoredHidden`）。
- 越界返回错误码 `out_of_range`，报文带 `bound` 上下界；`0`、空、false 之间仍严格区分。

### 有界覆盖检查（本迭代新增，核心）
设计者改一个条件后，**随手预览填一次不报错，不代表每个分支都能正常提交**。因此新增“只在设计者声明的有限测试域内”的覆盖检查：

- **声明有限测试域**（`testDomain`）：布尔含 `未答 / false / true`，单选含 `未答 / 各选项`，十进制列出有限精确定点值，文本列出有限字符串。**未答、空字符串 `""`、数值 `0` 三者按父任务区分**。
- **覆盖目标**：每条显示条件的真/假、每项必填的通过/失败、每个数值界的两侧（`within / below-min / above-max`）。
- **有效赋值**：所有用例只填“提交当时可见”的字段，隐藏字段一律取未答；本机草稿暂存**不参与**测试，因此不能借不可见答案制造一条看似可达的条件。
- **两种策略**：
  - **穷举**：枚举相关字段的完整笛卡尔积；但对条件无关且无覆盖目标的字段保持未答，记录“实际访问组合数”而非理论空间。
  - **符号**：按目标依赖（祖先字段）拓扑求解见证，把对叶子条件等价的取值折叠，十进制按精确定点比较；完整编码空值、显示依赖与精确数值比较。
- **不可达必须给依据**：只有穷举“已穷尽”或符号“约束不可满足”时才标 `unreachable`；预算用尽的保持 `unknown`（未核查完），**没找到样本不能直接标死分支**。
- **隔离运行 + 真实服务端校验**：每个用例在临时测试版本 `is_test=true` 的独立草稿中通过真实 `POST /submit` 提交，对比有效字段集合、错误字段与提交结果；差异定位到具体条件与定义版。测试提交不进正式提交列表，临时副本也不出现在设计者表单列表。
- **回归集**：设计者可保存。字段改类型 / 改选项 / 删除后，旧用例按**稳定 id** 判定“待适配”，**不按同名字段自动接续**。
- **预算用尽**时展示已覆盖目标、见证与未核查范围；只有完整检查后才允许说“声明域内无未覆盖可达目标”。

示例（“先问是否设备、是才要求编号，编号域={未答, ABC}”）：生成
1. 显示且缺号的失败（`carry=true` 未填 `no`）；
2. 显示且有号的成功（`carry=true, no=ABC`）；
3. 隐藏且不提交号的成功（`carry=false`）。
若再加一条 `下游 = (carry=false 且 no=ABC)`，覆盖检查会报告它**不可达**——因为 `carry=false` 时 `no` 隐藏为空，`equals(no,ABC)` 恒假（穷举:已穷尽，符号:约束不可满足）。

### 十进制（拒绝二进制浮点）
- 值以**整数 minor units + 声明 scale** 保存（例如 `0.10` @ scale=2 → `10`），前后端都用整数/BigInt 运算。
- 输入小数位超过声明精度直接**拒绝**（错误码 `decimal_precision`），绝不静默舍入；输入浮点数或指数表示同样拒绝。
- 呈现时按 scale 还原为 `"0.10"` 这样的精确字符串。

### 求值策略（解释 vs 编译）
- **解释模式**：每次填写重新遍历条件定义求值，易跟随新定义，但大表反复解析。
- **编译模式**：发布时把每个字段的条件编译成后缀指令序列（`ISEMPTY/EQ/NUM/AND/OR/NOT`），同版复用；发布或引擎语义变化（`ENGINE_VERSION` / 定义哈希变化）时自动判定计划过期并需重建。
- 发布时同时用**随机 + 边界探针**对照解释语义核对编译计划，不一致则拒绝发布。
- **设计预览、填写、服务端复核三处使用同一引擎语义**，产出相同有效集合。

### 版本与提交
- 发布生成**不可变表单版本**（`form_version`），草稿绑定其 `version_id`；设计改稿不影响已填记录。
- 提交携带：`requestNo` 请求号、`draftRevision` 草稿修订、`versionId`。
  - **同请求号同内容**重试 → 返回原提交结果（`idempotentReplay: true`）。
  - **同请求号不同内容** → `409 request_conflict`。
  - 草稿版本已非最新发布版 → `409 stale_version`（旧版提交被拒）。
  - 草稿修订号过期 / 两端同时保存 → `409 draft_conflict`（乐观锁）。

---

## 2. 目录

```
backend/
  app/
    core/model.py        # 定义校验：id/类型/操作数类型/未知引用/环检测/拓扑
    core/decimal_util.py # 精确定点解析（整数 minor units）
    core/engine.py       # 解释求值 + 编译计划 + 数值界 + 探针核对
    core/coverage.py     # 有界用例生成（穷举/符号）、覆盖目标、不可达依据、回归适配
    core/seed.py         # 虚构样例“家用辅助器具登记表”
    services/            # forms / drafts / submissions / bench / coverage
    main.py              # FastAPI 路由（API + 可选托管前端）
    openapi.py           # OpenAPI 3.1 标签化文档 + Swagger UI
  tests/test_api.py      # 26 个后端/Python 语义 + 覆盖检查测试
  scripts/gen_parity.py  # 生成跨引擎一致性夹具
frontend/
  src/engine.ts          # 与后端逐字对齐的 TS 引擎（解释 + 编译 + 数值界）
  src/decimal.ts         # BigInt 精确定点
  src/pages/             # 总览 / 设计 / 填写 / 提交列表 / 验证实验室 / 覆盖检查
  src/__tests__/         # 11 个引擎语义测试 + 265 条跨引擎夹具
shared/parity-fixtures.json
Dockerfile / docker-compose.yml
```

---

## 3. 本地启动（容器内已预装运行时）

### 方式 A：Docker Compose（评审环境含 Docker 时）
```bash
docker compose up --build
# 前端+API: http://localhost:8000   Swagger: http://localhost:8000/docs
```
Compose 会起 PostgreSQL 18 与单服务（FastAPI 同时托管构建后的 SPA）。
> 说明：当前开发容器内没有 docker CLI，因此 Compose 镜像构建未在本轮实测；本轮实测走的是方式 B 的直接运行与完整测试。

### 方式 B：本机直接运行（本仓库默认预装了 PG）
```bash
# 1) 后端
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
DATABASE_URL=postgresql://ccdev:ccdev@127.0.0.1:5432/ccdev FORMS_SCHEMA=forms_dev \
  .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
# 表结构在启动时自动建立；样例表单自动 seed 并发布 v1

# 2) 前端（开发热更新，代理 /api 到 8000）
cd frontend
/opt/node-22/bin/npm install
/opt/node-22/bin/npm run dev   # http://localhost:5173
```
> 只跑单服务也可：`cd frontend && npm run build` 后，FastAPI 会托管 `frontend/dist`，直接访问 `http://localhost:8000`。

---

## 4. 本地账号（虚构）

| 用户名 | 密码 | 角色 |
| --- | --- | --- |
| `admin` | `admin123` | 设计者（建表/发布） |
| `clerk` | `clerk123` | 填写员 |
| `reviewer` | `review123` | 复核员 |

页面左下角可切换身份（通过 `X-User` 请求头传递）。所有数据为虚构样例。

---

## 5. 验证方式

### 自动化测试（已实际执行通过）
```bash
# 后端 26 个测试（使用隔离 schema forms_test，自动重建）
cd backend
FORMS_SCHEMA=forms_test .venv/bin/python -m pytest tests -q
# 实测 => 26 passed

# 前端 276 个测试（11 语义 + 264 跨引擎一致性夹具 + 1 夹具计数自检）
cd frontend
/opt/node-22/bin/npm test        # 实测 vitest run => 276 passed
/opt/node-22/bin/npm run typecheck
```
跨引擎一致性夹具由 `backend/scripts/gen_parity.py` 生成，后端与前端同一组 264 个用例逐一比对 `visible/effective/errors/ignoredHidden`，确保三处（预览/填写/复核）语义一致。本迭代引擎版本升为 `ENGINE_VERSION=2`（新增数值界校验），夹具已随之重建。

### 已实测验证的结论（本轮）
- 后端 pytest：**26 passed**；前端 vitest：**276 passed**；`tsc -b` 无错误；`vite build` 成功。
- 有界覆盖：样例表单 23 个覆盖目标全部可达；设备/编号/下游示例正确把“设备否且编号参与下游条件”报告为 **不可达**（穷举已穷尽 + 符号约束不可满足）；13 个用例在隔离填写器运行并经真实服务端校验 **13/13 一致**；测试提交 `is_test=true` 不进正式列表、临时副本不出现在表单列表。
- 数值界：`[1,10]` 的 `1/10` 通过、`0/11` 出界、隐藏字段不检验；`0.10` 在 `[0.09,0.11]` 内精确保留。
- 无关字段演示：在一张“设备条件表”上再加 **10 个单选 + 3 个布尔** 的无关字段（均不影响任何条件、也非覆盖目标），理论全空间 254,803,968，实际只枚举 9 组合、最终访问 8 次（这 13 个无关字段保持未答），报告记录的是实访组合而非理论空间。
- 回归集：字段 `text→decimal` 改类型后旧用例标 `needs_adaptation`（`type_changed`），不按同名字段接续。
- 通过真实 ASGI/HTTP 栈：`/`（SPA）200、`/docs` 及 `/openapi.json` 200。
- （历史迭代沿用）浏览器实测：设备改“否”后隐藏并暂存、`0.100` 被拒、`0.10` 保留、隐藏值不进正式答案、幂等重放与 `stale_version` 等结论不变。

### 手工验证脚本（浏览器中）
打开 `http://localhost:8000`，按下列步骤复现题目要求：

1. **“先填设备再改否”**：进入样例“填写”页 → 开始填写 → “是否携带设备”选“是”，填设备编号与类别 → 改回“否”。
   → 设备字段隐藏，输入进入右侧“本机草稿暂存”；提交后“已丢弃的隐藏字段”含 `device_no/device_kind`，正式有效答案中不含设备号。
2. **金额 0 / 空 / false / 0.10**：`设备数量=0` 或留空都会让“申请补贴金额”隐藏；数量=2 时填 `0.100` 会被拒绝（精度），`0.10` 原样保留。
3. **设计预览**：设计页切到“预览”，与填写页、服务端复核得到相同有效集合。
4. **验证实验室**（左侧导航）一键运行全部：
   - 客户端伪造隐藏值 → 服务端丢弃；
   - 循环条件 → 发布被拒（`a → b → a`）；
   - 未知字段 / 类型不符 → 被拒（`unknown_ref`、`operand_type`）；
   - 旧版草稿提交 → `409 stale_version`；
   - 两端同时保存 → 一方成功、一方 `409 draft_conflict`；
   - 20 分支重复填写性能对照（解释 vs 编译）；
   - 有界覆盖：设备/编号/不可达下游 → 两路求见证并隔离运行。
5. **覆盖检查**（左侧导航 “覆盖检查”）：
   - 选择登记表 → 选生成策略（穷举/符号/两路）→ 运行；概览显示覆盖/不可达/未核查完，工作记录区分理论全空间与实访组合；
   - 覆盖目标表逐项给出状态 + 依据（穷举已穷尽 / 符号约束不可满足 / 见证）+ 见证赋值；
   - 用例在隔离填写器运行并真实调用服务端校验，“服务端接受/拒绝”与“与预期一致”逐条显示，不一致定位到条件；测试记录不进正式提交列表；
   - “保存为回归集”后可在同页重跑；改字段类型/选项/删除后旧用例标“待适配”，不按同名接续。

### OpenAPI / Swagger UI
- 文档：`http://localhost:8000/docs`（OpenAPI 3.1，按 `meta/forms/engine/drafts/submissions/coverage` 分组，含本地账号安全方案 `X-User`）。

---

## 6. 关键 API 速览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/forms` · `/api/forms/{id}` | 列表 / 详情（含依赖图与版本） |
| PUT | `/api/forms/{id}/draft` | 保存设计草稿（校验失败 422） |
| POST | `/api/forms/{id}/validate` | 仅校验定义，返回依赖图 |
| POST | `/api/forms/{id}/publish` | 发布不可变版本 + 编译并核对条件计划 |
| POST | `/api/forms/{id}/preview` | 用当前定义（解释语义）预览有效集合 |
| POST | `/api/versions/{vid}/evaluate` | 服务端复核任意答案的有效集合 |
| POST | `/api/versions/{vid}/plan/rebuild` | 重建并核对编译计划 |
| POST | `/api/drafts` | 基于版本创建草稿 |
| PUT | `/api/drafts/{id}` | 乐观锁保存（`expectedRevision`） |
| POST | `/api/drafts/{id}/submit` | 正式提交（幂等请求号 + 版本 + 修订） |
| POST | `/api/forms/{id}/coverage` | 有界覆盖检查（穷举/符号/两路），隔离运行并真实服务端校验（`is_test` 不入正式列表） |
| POST | `/api/forms/{id}/coverage/regressions` | 保存回归集（冻结答案 + 引用字段指纹） |
| GET | `/api/forms/{id}/coverage/regressions` | 列出回归集 |
| POST | `/api/coverage/regressions/{rid}/rerun` | 按当前定义重跑；字段变化标“待适配” |
| GET | `/api/submissions` | 提交列表（服务端复核快照，默认排除 `is_test` 测试记录） |
| POST | `/api/versions/{vid}/bench` | 20 分支解释/编译性能对照 |

---

## 7. 设计取舍说明

- **发布即编译**：每次发布同时编译条件计划并用解释引擎对拍，保证两者一致后才可发布；引擎版本或定义哈希变化时计划自动失效。
- **三处同源**：前端 `engine.ts` 与后端 `engine.py` 采用相同的数据形状与拓扑排序，264 条夹具用例逐条比对锁定一致性。
- **十进制无浮点**：全链路整数 minor units（Python `int` / TS `BigInt`），超精度拒绝而非舍入。
- **隐藏值不可伪造**：服务端以自身求值结果为准，客户端塞入的隐藏字段一律丢弃并记录于 `ignoredHidden`。
- **覆盖只证声明域**：有界覆盖工具从不宣称覆盖任意输入；不可达只在“穷举已穷尽”或“符号约束不可满足”时判定，预算用尽保持 `unknown`。无关字段保持未答使实访组合远小于理论空间，报告区分三者的组合数。
- **用例隔离**：覆盖/回归用例在 `is_test=true` 的临时版本与草稿中经真实服务端 `submit` 运行，测试记录与临时副本都不进入正式列表；隐藏字段只以未答参与，本机暂存不参与。
- **回归按稳定 id 适配**：保存时冻结每个用例的答案与其引用字段的指纹；改类型/改选项/删字段后按 id 判定“待适配”，绝不按同名字段自动接续。
- **数值界精确且仅对可见字段**：闭区间按整数 minor units 精确定点比较，隐藏字段不检验，越界返回 `out_of_range` 并附上下界。
