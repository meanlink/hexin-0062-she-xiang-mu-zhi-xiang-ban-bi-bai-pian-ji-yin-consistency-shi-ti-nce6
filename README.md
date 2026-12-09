# 舌响 · 木制响板闭摆片击音一致性试替

渔歌民乐教室的志愿老师用木制响板教合拍。换件时，单片声音清楚也可能左右声底不同，甚至复听才遇到连击。过去更换时直接擦掉旧序号，回查很费时。这里登记左右片和卡耳、合成击音包络、两片配套及独立复听，保存前后序号。

| 环节 | 工作 |
|---|---|
| 木片档案 | 管理左右手和卡耳宽度，查原有配套。 |
| 模拟击音 | 输入低频占比和 12 个包络读数，异步判断清晰、抖响或闷。 |
| 配片试替 | 单片合格、左右安装匹配且低频差不超过夹座约定值。 |
| 独立复听 | 检查双击及重测差异，失败保留旧两件，通过才更改现用序号。 |

```sh
cp .env.example .env
docker compose config --quiet
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
```

网关 `http://127.0.0.1:18491`，FastAPI `19491`，PostgreSQL `17991`，`GET /openapi.json` 获取接口。账号 viewer、operator、admin 通过 `POST /auth/login` 获取 JWT，密码分别为 `viewer-hexin-demo`、`operator-hexin-demo`、`admin-hexin-demo`。权限为查询、采声与配片、独立复听与审计。

1. 09:00 查 `WOOD-CLASS-12` 的 `OLD-L`、`OLD-R`。
2. 09:15 输入 `cand-left-12bins.json`，峰值 0.98，低频 0.34，模型判清晰。
3. 09:18 右片第一读数 0.56，比左片差 0.22，停止配套。
4. 09:27 右片另一读数 0.39，与左片匹配，保留旧两件编号并开复听单。
5. 09:40 发现双击，记录结果并继续使用旧组合。
6. 09:53 复听 0.35、0.38，双击解除，签发新组合。

模型提取低频、峰值、归一化峰位、尾段能量分数与尾段摆动量，标准化后用 sklearn RBF SVM，`C=4`。训练依赖三类共至少 30 条，演示为 72 条，固定历史可重算。复听要求对单片试敲值的误差不超过 0.05，也需要两片低频差在夹座门限内。

接口为 `GET /plates`、`GET /clapper-sets/{id}`、`POST /plates/{id}/strikes`、`GET /strikes/{id}`、`POST /clapper-sets/{id}/pairs`、`GET /listening-pairs/{id}` 和 `POST /listening-pairs/{id}/relisten`。

## 备用片借用（三班同借一对）

三个班在夹座配片时同借库里仅有的一对备用片：早课班要整对，晚课 A 班缺左边、晚课 B 班缺右边。规则与接口：

* **资格判定含限值**：试敲都清晰，唯一门槛是低频差不超过夹座约定的 8 个百分点。库内以 0..1 比率存储（0.08 即 8 点）；请求可用 `bass_delta_points`（百分点）或 `bass_delta`（比率）。`delta <= 0.08` 压线合格，`delta > 0.08` 超一点即判 `ineligible`。
* **按轮栅栏 + 原子裁决**：一轮三班并发申请，到齐后在同一临界区/事务内裁决。早课合格即许诺整对；早课不合格时晚课 A、B 各取所需一边，可同时配齐。只要存在合格申请就至少配齐一个班。
* **同一片不重复许诺**：内存后端在裁决函数内做防御性校验；PostgreSQL 后端由 partial unique index `spare_piece_no_double_booking` 兜底。
* **重试不改判、不换班**：`(轮次, 班级)` 与 `(轮次, idempotency_key)` 双重幂等。回执丢失后带同一 `idempotency_key` 重试，返回首条申请的当前状态，不会改写夹座、读数或领片班级。
* **按夹座查询**：`GET /spare-loans/rounds/{spare_set_code}/{round_no}/clamps/{clamp_id}` 直接查到资格与借片结果。

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/spare-loans/sets` | admin | 登记一对备用片（左右各一） |
| GET | `/spare-loans/sets` | 任意登录 | 列出备用片档案 |
| POST | `/spare-loans/applications` | operator/admin | 三班并发申请，阻塞至本轮裁决可查 |
| GET | `/spare-loans/rounds/{set}/{round}/clamps/{clamp}` | 任意登录 | 按夹座查资格与借片结果 |
| GET | `/spare-loans/rounds/{set}/{round}` | 任意登录 | 一轮三班的裁决总览 |

存储后端由 `SPARE_STORE` 选择：`memory`（默认，进程内、零外部依赖，单进程并发安全）或 `postgres`（咨询锁 + 事务 + 唯一索引，迁移见 `migrations/050_spare_piece_loans.sql`）。领域策略在 `domain/spare_policy.py`，两套后端接口一致。

测试与压测（在 `backend/` 下）：

```sh
python -m pytest tests/                                   # 23 个单元/存储/HTTP 测试
python -m scripts.bench_spare_inproc                      # 进程内业务路径延迟基准（p95 亚毫秒）
SPARE_STORE=memory python -m scripts.perf_spare_loans     # 32 轮×3 班真实 HTTP，p95 目标 <=80ms
```

压测脚本同时报告原始分位与剔除宿主调度停顿后的稳态分位（本机为超卖容器，load 约 2 倍 vCPU，偶发停顿属环境噪声而非业务锁等待）。


角色在 `core/access.py`、`migrations/001_core.sql` 和路由，音质分类及配片状态在 `migrations/020_strike_stand.sql` 至 `040_independent_listen.sql`、`domain/strike_svm.py`、`domain/pairing.py` 与 `domain/listening.py`；备用片借用在 `migrations/050_spare_piece_loans.sql`、`domain/spare_policy.py`、`domain/spare_store.py` 与 `domain/spare_pg_store.py`。五服务为 Nginx、FastAPI、Python worker、PostgreSQL、Redis。领域实现与迁移在 `backend/domain/`、`backend/migrations/`，配置见 `.env.example`。机外部署换独立口令；重置演示用 `docker compose down -v --remove-orphans`。MIT License。
