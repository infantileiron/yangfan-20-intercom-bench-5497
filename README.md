# 弦线剧场·对讲接头台架复检

根据无故障标签的正常台架参考，筛出应重插复测、回查供电或查屏蔽的接头。

## 业务背景

弦线剧场设备轮值组，6 人，负责巡演后 4 线有线对讲接头的回收与下次出库。

返库工程师在台架用固定测试负载记录 4 个通道，人工逐件对照过去的典型读数，取最异常一组安排复测。

- 停用故障样件没有统一标注。
- 各通道单位与尺度差别大，逐项阈值漏掉组合偏离。
- 复测人员需要按屏蔽、接触与供电分台拿件。

- 上游输入为读入相同工作台与负载条件下的正常参考件、独立正常留出件和本批待检件的 CSV。
- 下游交付为交接接头编号、异常程度和复检台架。现场复测仍需确认故障，模型不定位电路根因。

## 算法与数据口径

**RobustScaler + RBF 单类 SVM、独立留出经验尾阈值与跨台换算路线**

正常参考集中在主台，巡演各台读数相对主台有系统偏差。只在主台正常参考件上拟合每通道的中位数/IQR 及 RBF 单类边界，独立正常留出组用于从决策函数低尾分位取阈值。

跨台换算按**同一接头的配对读数**拟合每通道仿射换算（`split=pair_fit` 的行才参与拟合）。路线允许经中间台接到主台（如 `巡C→巡A→主台`），每跳都用配对拟合，再合成整条路线。每条路线都用**独立验算件**（`split=pair_check`，绝不参与任何拟合）按给定误差上限验算；误差按通道主台参考中位数的相对百分比取各通道最大值，多跳时按相对误差连乘保守合成。

待检件换算到主台后按主台模型打分，低于阈值即返检，再用相对正常参考的最大绝对稳健偏差分派台架。满足误差上限的路线称为合格路线：

- **照常分台**：至少一条合格路线，且这些合格路线给出的分台结论一致；
- **待核（无合格路线）**：没有任何路线通过验算，或该台没有任何可用配对换算；
- **待核（路线分歧）**：存在多条合格路线但分台结论不一致。

参考样本不足、常量通道或缺待检记录时终止。晚到的配对记录可作为新数据版本导入，对原计算单提交重算，只重算待核件；重算结果回写原计算单，已签发交接单与原复核结论保持不变，重试不新增交接单。分台接口对每个接头给出换算依据（所用路线、最大验算误差）或待核原因。

种子文件名为 `弦线_IC-B26_对讲台架记录.csv`。CSV 按下表顺序提供字段，最多 5,000 行。样本编号在同一数据版本内唯一。服务用规范化行内容的 SHA-256 对导入去重并保留实际计算所用的输入版本。

| 列 | 用途 | 类型 | 范围或选项 |
|---|---|---|---|
| `sample_id` | 台架记录号 | text | 见业务口径 |
| `connector_id` | 接头编号 | text，可空 | 配对记录必填；空时按 `sample_id` 对齐 |
| `split` | 用途 | text | `reference`、`validation`、`pending`、`pair_fit`、`pair_check` |
| `bench` | 台架 | text，可空 | 空视为 `主台`；配对记录必填 |
| `batch` | 架位批次 | text | 见业务口径 |
| `contact_milliohm` | 触点电阻 mΩ | number | 0 至 400 |
| `ripple_mv` | 负载纹波 mV | number | 0 至 120 |
| `dropout_ms` | 摇插瞬断 ms | number | 0 至 25 |
| `shield_milliohm` | 屏蔽连续性 mΩ | number | 0 至 600 |

参考件与留出件均按主台读数提供。配对记录按同一 `connector_id` 在不同 `bench` 各一行：`pair_fit` 用于拟合换算，`pair_check` 只用于验算，同一接头不能同时出现在两类。计算参数为 **正常留出低尾百分位**，取值 2 至 25，默认 10；换算参数为 **验算误差上限 %**，取值 0.1 至 25，默认 3。两者分别在 `POST /api/runs` 的 JSON 中用 `parameter` 和 `error_limit` 传入。

## 一次当班交接

1. 08:40 返库员交来弦线_IC-B26_对讲台架记录.csv，含主台参考与本批待检，以及各台同接头的配对读数。
2. 08:50 分析员核对 110 条正常参考、40 条独立留出，确认 8 件主台待检与 5 件巡演台待检接头。
3. 09:05 提交正常低尾百分位 10、换算误差上限 3% 的计算单。
4. 09:10 巡A、巡B 按直接路线换算分台，巡C 经巡A 两跳换算到主台；巡D 无配对记录、巡E 路线分台分歧，均先待核。
5. 09:15 下载全部接头评分、换算依据与待核原因，复核员对屏蔽返检件签发交接。
6. 09:25 补到巡D 的配对记录后重算待核件，重试不新增交接单。

## 快速启动

在本项目根目录执行。复制示例环境前先检查是否已有 `.env`。示例中的连接口令供本机演示，部署时为每个项目设置独立的 JWT 密钥和数据库口令。

```sh
test -e .env || cp .env.example .env
docker compose config --quiet
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://127.0.0.1:19459/healthz
```

API 使用 `http://127.0.0.1:19459`，接口定义为 `/openapi.json`。数据库端口为 `127.0.0.1:17959`。Nginx 网关、FastAPI、Python worker、MySQL 8.0 和 Redis 组成完整服务。数据库、队列缓存和 CSV 文件使用各自的命名卷。

| 演示账号 | 权限 |
|---|---|
| `analyst@demo.local` | 读取，导入 CSV，提交计算 |
| `reviewer@demo.local` | 读取，签发或暂缓交接 |
| `viewer@demo.local` | 只读，下载结果和已签发的交接单 |

演示账号共用密码 `Yangfan-demo-2026`。关闭自动初始化可设 `SEED_DEMO=false`，也可以执行上述 seed 命令手动初始化。已有数据和账号保留原有内容。

## API 流程

| 操作 | 接口 | 要点 |
|---|---|---|
| 获取 JWT | `POST /api/auth/login` | JSON 包含 `email` 和 `password`。后续请求传 `Authorization: Bearer <token>` |
| 查看数据 | `GET /api/datasets` | 返回数据版本与校验和。附加 `/{dataset_id}/csv` 下载有效 CSV 样板 |
| 导入数据 | `POST /api/datasets` | JSON 包含 `name` 与完整 CSV 字符串 `csv` |
| 创建计算 | `POST /api/runs` | JSON 包含 `dataset_id`、`label`、`parameter`，可选 `error_limit`，返回计算 ID |
| 取结果 | `GET /api/runs/{run_id}` | 等待 `succeeded` 或 `failed`，完成后附加 `/csv` 下载结果 |
| 重算待核件 | `POST /api/runs/{run_id}/recompute` | JSON 包含含新配对记录的新 `dataset_id`，可选覆盖 `parameter`、`error_limit`；只重算原计算单的待核件，结果回写原单 |
| 查业务交接建议 | `GET /api/domain/bench-routing/{run_id}` | 返回返检队列、常规件、待核件与各自换算依据或待核原因 |
| 签审 | `POST /api/runs/{run_id}/review` | JSON 包含 `decision`、`samples`、`note`；待核件不能签发 |
| 下载交接单 | `GET /api/runs/{run_id}/handoff.csv` | 签发后可下载，包含选中样本、换算依据与交接记录 |
| 查审计 | `GET /api/audit` | 最近 100 条业务变更 |

可用 Python 标准库解析登录返回的 JWT：

```sh
API=http://127.0.0.1:19459
TOKEN=$(curl -fsS "$API/api/auth/login" -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -fsS "$API/api/datasets" -H "Authorization: Bearer $TOKEN"
```

## 开发与运行

- `backend/src/business` 实现本项目的输入、算法和业务交接，主要模块为 `algorithm.py`, `boundary.py`, `conversion.py`, `demo.py`, `dispatch.py`, `features.py`, `handoff.py`, `profile.py`, `recommendations.py`, `recompute.py`, `routes.py`。`conversion.py` 负责配对拟合、多跳路线合成与验算，`dispatch.py` 负责换算后分台与待核判定，`recompute.py` 负责晚到配对后的待核重算。
- `backend/src/routes`、`controllers`、`services` 处理 HTTP、数据版本、异步执行、签审、导出和审计。
- `backend/src/models`、`schemas` 定义持久化和接口数据。角色 `analyst/reviewer/viewer`、任务状态 `queued/running/succeeded/failed`、决定 `approve/hold` 定义在 `backend/src/constants/workflow.py`，被路由、worker、请求模型和数据模型使用。
- `backend/migrations/bootstrap.py` 初始化数据库表。修改代码后可执行 `docker compose up -d --build --wait` 重新装载。
- 离线自检：`cd backend && PYTHONPATH=. python3 -m unittest discover -s tests -v`，覆盖路线拟合、验算件隔离、多跳合成、待核三态与重算幂等，无需数据库或 Redis。
- 本地开发可以先用 Compose 单独启动 `db` 和 `redis`，再在 `backend` 中按 `requirements.txt` 安装 Python 3.11 依赖。通过 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`JWT_ISSUER` 和可写的 `ARTIFACTS_DIR` 配置进程，运行 `uvicorn src.main:app --port 8000` 与 `python -m src.worker`。开发机的 Redis 可使用本地实例或为容器配置临时回环端口。
- `docker compose down` 停止本项目服务并保留数据卷。需要清空模拟数据时手动执行 `docker compose down -v --remove-orphans`。
- 业务示例均为模拟数据。模型输出供交接与现场复核。项目授权沿用工作区及交付方约定。

[验收记录](../../test-artifacts/yangfan-20-intercom-bench/TESTING.md)
