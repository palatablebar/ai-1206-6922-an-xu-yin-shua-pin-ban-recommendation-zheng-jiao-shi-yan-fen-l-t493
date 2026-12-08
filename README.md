> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# print_quote_ab — 按需印刷拼版推荐正交实验分流与色差客诉率自动熔断

纯 Python 3.11 标准库实现的按需印刷拼版推荐正交 A/B 分流、SRM 流量失衡检验、Welford 色差 $\Delta E$ 监控、色差客诉与裁切废品率自动熔断回切、毛利提升评估、SQLite WAL 乐观锁换版及哈希链凭证账本服务。

## 目录结构

- `src/print_quote_ab/press_req_router/`：印刷纸张克重、色别、印数、纸张与开本全半角清洗与 SHA-256 盐值正交分桶
- `src/print_quote_ab/impose_ortho_matrix/`：四档优先级冲突仲裁与半开 UTC `[start, end)` 时间窗检验
- `src/print_quote_ab/impose_quote_router/`：规格簇共组划分、大印厂打散、纸材/开本定向选策略与正式单凭证幂等入账
- `src/print_quote_ab/srm_ratio_watchdog/`：Pearson 卡方 SRM 比例失衡检验与单趟 Welford $\Delta E$ 均值方差监控
- `src/print_quote_ab/color_fault_breaker/`：色差 $\Delta E$、色差客诉率与裁切废品率自动熔断状态机
- `src/print_quote_ab/press_uplift_eval/`：平移 LogSumExp 毛利提升评估与空桶、零转化安全边界处理
- `src/print_quote_ab/print_exp_registry/`：SQLite WAL `BEGIN IMMEDIATE` 乐观锁实验换版与下游 `config_hash` 广播失效
- `src/print_quote_ab/impose_ab_ledger/`：SHA-256 哈希链分流与熔断凭证台账及原子 `os.replace` 快照导出
- `src/print_quote_ab/press_ab_probe/`：温度缩放校准 ECE、Helmholtz 自由能分布外拒判与流量污染审计
- `src/print_quote_ab/ab_pipeline.py`、`sqlite_ledger.py`、`rest_server.py`、`cli.py`：流水线编排、SQLite WAL 存储、HTTP API 与 CLI

## 快速验证

```bash
# 运行全部单元测试（零第三方依赖）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常与退化场景演示
PYTHONPATH=src python3 -m print_quote_ab.cli demo
PYTHONPATH=src python3 -m print_quote_ab.cli degraded

# 启动 HTTP JSON API（容器端口映射 19422:8000）
PYTHONPATH=src python3 -m print_quote_ab.cli serve --host 0.0.0.0 --port 8000
```

## HTTP 接口清单

- `GET /healthz`：健康检查与当前生效版本摘要
- `GET /routes`：接口路由清单
- `GET /api/registry/active`：查看当前实验版本与变更事件
- `POST /api/registry/publish`：乐观锁实验换版（过期版本返回 `409 Conflict`）
- `POST /api/registry/rollback`：手动触发回切基线策略
- `POST /api/router/bucket`：请求规范化与正交分桶
- `POST /api/matrix/arbitrate`：实验层与互斥域仲裁
- `POST /api/srm/check`：SRM 卡方检验与 Welford 方差监控
- `POST /api/breaker/evaluate`：色差客诉熔断评估与自动回切
- `POST /api/uplift/evaluate`：毛利提升与置信区间评估
- `POST /api/oos/probe`：温度缩放与 Helmholtz 自由能 OOD 检测
- `GET /api/ledger/entries`：查询哈希链台账并校验完整性
- `POST /api/ledger/export`：原子导出台账 JSON 快照
- `POST /api/pipeline/decide`：端到端拼版推荐分流裁决
- `POST /api/quote/decide`：规格簇分组定向报价与正式单凭证签发（探针单加 `"order_kind": "PROBE"`）
