# 按需印刷拼版推荐正交实验分流与色差客诉率自动熔断 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：基于 Python 3.11 纯标准库构建的按需印刷拼版推荐正交 A/B 分流与色差客诉自动熔断系统，集成 SQLite WAL 乐观锁实验版本管理、三下游缓存 `config_hash` 广播失效与防篡改哈希链凭证账本。
- 业务场景：印厂接单员提交按需印刷拼版报价推荐请求后，系统依次完成纸张克重与色别清洗、分布外及污染样本拒判、正交实验层盐值分桶与互斥域仲裁，并实时监控样本比例失衡（SRM）、色差 $\Delta E$ 波动、客诉率与裁切废品率，在异常发生时自动熔断回切基线拼版策略。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `press_req_router` | 克重/色别/印数全半角清洗与 SHA-256 盐值分桶 | `CLI route` / `POST /api/router/bucket` | `src/print_quote_ab/press_req_router/service.py` | `tests/test_press_req_router.py` |
| `impose_ortho_matrix` | 四档优先级仲裁与半开 UTC `[start, end)` 时间窗检验 | `POST /api/matrix/arbitrate` | `src/print_quote_ab/impose_ortho_matrix/service.py` | `tests/test_impose_ortho_matrix.py` |
| `impose_quote_router` | 规格簇共组划分、大印厂打散、纸材/开本定向选策略与凭证幂等入账 | `CLI quote` / `POST /api/quote/decide` | `src/print_quote_ab/impose_quote_router/service.py` | `tests/test_impose_quote_router.py` |
| `srm_ratio_watchdog` | Pearson 卡方 SRM 检验与单趟 Welford 方差监控 | `CLI srm` / `POST /api/srm/check` | `src/print_quote_ab/srm_ratio_watchdog/service.py` | `tests/test_srm_ratio_watchdog.py` |
| `color_fault_breaker` | 色差 $\Delta E$、客诉率与裁切废品率自动熔断状态机 | `POST /api/breaker/evaluate` | `src/print_quote_ab/color_fault_breaker/service.py` | `tests/test_color_fault_breaker.py` |
| `press_uplift_eval` | 平移 LogSumExp 接单毛利提升与空/零转化安全统计 | `CLI uplift` / `POST /api/uplift/evaluate` | `src/print_quote_ab/press_uplift_eval/service.py` | `tests/test_press_uplift_eval.py` |
| `print_exp_registry` | WAL 乐观锁换版、熔断回切与三模块缓存广播失效 | `CLI publish` / `POST /api/registry/publish` | `src/print_quote_ab/print_exp_registry/service.py` | `tests/test_print_exp_registry.py` |
| `impose_ab_ledger` | SHA-256 哈希链凭证落盘与 `os.replace` 原子导出 | `GET /api/ledger/entries` / `POST /api/ledger/export` | `src/print_quote_ab/impose_ab_ledger/service.py` | `tests/test_impose_ab_ledger.py` |
| `press_ab_probe` | 温度缩放 ECE 校准与 Helmholtz 自由能 OOD 拒判 | `CLI eval-oos` / `POST /api/oos/probe` | `src/print_quote_ab/press_ab_probe/service.py` | `tests/test_press_ab_probe.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 急停规则、互斥拼版域、正交层与基线同批命中 | 按配置顺序覆盖导致调换顺序后胜出策略漂移 | 显式按 `(PRIORITY_TIER_RANK, -priority_boost, layer_id, rule_id)` 排序仲裁并记录冲突集 | `src/print_quote_ab/impose_ortho_matrix/service.py` | `tests/test_impose_ortho_matrix.py::TestImposeOrthoMatrix::test_priority_arbitration_order_invariance` |
| 生效窗混杂 `+08:00` 与 `Z` 时区且首尾边界接续 | 闭区间边界重复命中或漏报同层分桶区间重叠 | 统一折算 UTC Epoch 并按 `[start, end)` 半开判定，同时扫描同域分桶区间重叠 | `src/print_quote_ab/impose_ortho_matrix/service.py` | `tests/test_impose_ortho_matrix.py::TestImposeOrthoMatrix::test_half_open_utc_boundary_and_overlap_detection` |
| 运营与熔断后台并发提交带旧版本号的策略变更 | 后提交写入无条件覆盖线上生效策略 | 在 SQLite WAL `BEGIN IMMEDIATE` 事务内校验 `expected_version == active_version` | `src/print_quote_ab/print_exp_registry/service.py` | `tests/test_print_exp_registry.py::TestPrintExpRegistry::test_wal_optimistic_lock_rejects_stale_revision` |
| `±500` 量级极端拼版报价 Logits 参与概率归一化 | `math.exp(x)` 上溢抛出异常或全负下溢成 `0/0` | 减去局部最大值计算平移 `shifted_logsumexp` 与 `shifted_softmax` 并与高精度 `Decimal` 对账 | `src/print_quote_ab/press_uplift_eval/service.py` | `tests/test_press_uplift_eval.py::TestPressUpliftEval::test_shifted_logsumexp_extreme_logits_precision` |
| 色差序列携带 `1e6` 偏移或冷门纸张零方差序列 | 平方差公式抵消出负方差或标准差分母为零崩溃 | 单趟 Welford 算法累积 `M2` 并在开方内部加 `eps`，零方差安全返回 `z_score=0.0` | `src/print_quote_ab/srm_ratio_watchdog/service.py` | `tests/test_srm_ratio_watchdog.py::TestSrmRatioWatchdog::test_welford_large_offset_and_zero_variance` |
| 冷门工艺分桶零样本、对照组零转化或全转化 | 相对提升率或双比例 Z 检验发生除零异常 | 显式标注 `EMPTY_BUCKET`、`ZERO_CONVERSION_CONTROL`、`DEGENERATE_ZERO_VARIANCE_UPLIFT` | `src/print_quote_ab/press_uplift_eval/service.py` | `tests/test_press_uplift_eval.py::TestPressUpliftEval::test_empty_and_zero_conversion_bucket_guards` |
| 烫金薄膜等超域印件或污染流量配合平坦 Logits 入流 | 未校准概率盲目分入实验组抬高色差客诉 | 温度缩放校准、Helmholtz 自由能计算、材料白名单与污染前缀联合拒判并转人工核价 | `src/print_quote_ab/press_ab_probe/service.py` | `tests/test_press_ab_probe.py::TestPressAbProbe::test_free_energy_and_domain_ood_rejection` |
| 实验换版或色差熔断回切后下游缓存仍存旧配置 | 请求沿用旧规则矩阵或旧阈值继续分流 | 更新 `config_hash` 并同步广播失效 `impose_ortho_matrix`、`color_fault_breaker`、`impose_ab_ledger` | `src/print_quote_ab/print_exp_registry/service.py` | `tests/test_end_to_end.py::TestEndToEndPrintQuoteAb::test_breaker_rollback_broadcast_invalidates_downstream_caches` |
| 大印厂独占一组或规格切得过细拆散相近订单 | 组间样本量差距拉大触发 SRM，或过细分组丧失统计效能 | 以归一化 `(纸材, 开本)` 规格簇为共组基准，中小租户按 `租户|簇` 共组；`whale_tenants` 大印厂分组键升级为 `租户|簇|克重档|色别族` 确定性摊入多组 | `src/print_quote_ab/impose_quote_router/service.py` | `tests/test_impose_quote_router.py::TestSpecClusterGrouping::test_whale_tenant_sharded_across_groups_while_small_tenant_stays_together` |
| 同租户同规格换单号复查分组漂移 | 报价复查结果不可复现、对账困难 | 分组哈希材料 `salt:config_version:assignment_key` 不含单号，同版本内复查可复现，换版重洗 | `src/print_quote_ab/impose_quote_router/service.py` | `tests/test_impose_quote_router.py::TestSpecClusterGrouping::test_same_tenant_same_spec_different_order_ids_reproduces_group` |
| 纸材或开本不符的实验规则参与报价 | 白卡策略误用于铜版订单引发色差客诉 | 定向硬过滤优先于优先级排序，不符规则记入回执 `excluded_rules` 并写明命中维度 | `src/print_quote_ab/impose_quote_router/service.py` | `tests/test_impose_quote_router.py::TestQuoteTargeting::test_mismatched_substrate_and_format_rules_never_participate` |
| 并发重试同一正式单或探针单混入正式流量 | 凭证重复入账、凭证序号被探针占用 | `UNIQUE(租户, 单号, 版本)` + `BEGIN IMMEDIATE` 串行化去重，凭证与链条目同事务原子入账；探针单纯模拟不占凭证不写台账 | `src/print_quote_ab/impose_quote_router/service.py`、`src/print_quote_ab/sqlite_ledger.py` | `tests/test_impose_quote_router.py::TestQuoteVoucherBooking::test_concurrent_retries_of_same_formal_order_book_exactly_once` |

## 4. 核心一致性与工程不变式
- **版本单调与广播失效一致性**：`print_exp_registry` 在 SQLite WAL `BEGIN IMMEDIATE` 锁下严格单调递增版本号并更新 `config_hash`，提交后立即向 `impose_ortho_matrix`、`color_fault_breaker`、`impose_ab_ledger` 广播失效本地缓存，消除跨模块配置漂移。
- **确定性分桶与台账可验证性**：同一印件租户、纸张、开本、色别与克重在相同盐值下始终输出一致分桶编号；`impose_ab_ledger` 每条分流裁决与熔断凭证经 `prev_hash` 形成 SHA-256 哈希链，导出快照通过同目录临时文件配合 `os.replace` 原子替换落盘。
- **报价分组可复现与凭证幂等**：报价分组键只含租户与规格簇（大印厂附加克重档与色别族），哈希材料绑定 `config_version` 且不含单号，同一版本内复查可复现；正式单凭证以 `UNIQUE(租户, 单号, 版本)` 幂等锚定，凭证行与哈希链 `QUOTE_VOUCHER` 条目在同一事务内原子提交，探针单不占用正式凭证序号。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库实现，无任何第三方运行时包依赖，支持离线只读环境与 Apple Silicon / x86_64 容器直接执行。
- 已知非目标范围：不包含分布式消息队列消费端与多节点 Raft 共识锁，单机写入串行化由 SQLite WAL 事务保障。
