# print_quote_ab 数据契约与状态机规范

## 1. 印件请求规范化契约
- `press_order_id`：订单号，经 NFKC 全半角归一并去除多余空白；缺失标记 `MISSING_ORDER_ID`。
- `paper_gsm`：纸张克重（整数克/平方米），清洗 `克`/`g`/`gsm` 后校验 `[45, 500]`；越界标记 `OUT_OF_RANGE_GSM`。
- `color_spec` -> `color_mode`：映射至 `CMYK_4_0`、`CMYK_4_4`、`CMYK_PLUS_SPOT`、`MONO_1_0`、`MONO_1_1`；无法识别标记 `UNSUPPORTED_COLOR_MODE`。
- `run_copies`：印数，剥离千分位逗号与 `张`/`份`/`印`/`册`/`本` 后校验 `[1, 200000]`。
- `sheet_format`：归一为 `A4`、`A3`、`QUARTO_16K`、`FOLIO_8K`、`B2_HALF_SHEET`、`B1_FULL_SHEET`。
- `substrate_type`：归一为 `coated_art`、`uncoated_offset`、`ivory_card`、`kraft_board`、`matte_art`。

## 2. 优先级仲裁与时间窗契约
- 优先级等级（数值越小越优先）：`EMERGENCY_STOP (0)` < `MUTEX_DOMAIN (1)` < `ORTHO_LAYER (2)` < `BASELINE_FALLBACK (3)`。
- 排序键：`(PRIORITY_TIER_RANK[tier], -priority_boost, layer_id, rule_id)`，保证与输入规则列表顺序无关。
- 时间窗判定：所有时间统一换算 UTC Epoch 秒，判定满足 `start_epoch <= eval_epoch < end_epoch`。
- 重叠检查：同一 `(layer_id, mutex_domain)` 内，若两规则时间区间严格相交且分桶区间 `[bucket_start, bucket_end)` 严格相交，产出 `TIME_WINDOW_OVERLAP`。

## 3. 质量护栏与熔断状态机
- SRM 卡方检验：对多臂流量执行 Pearson $\chi^2$ 检验并计算上尾概率 $p$，当 $p < \alpha$（默认 `0.001`）标记 `SRM_DETECTED`。
- Welford 监控：单趟累计样本均值与 $M_2$，方差计算免受 $10^6$ 大常数偏移影响；零方差桶输出 `variance=0.0`、`z_score=0.0`、`ZERO_VARIANCE_BUCKET`。
- 熔断状态转移：`ARMED_ACTIVE` -> 触发 `COLOR_COMPLAINT_RATE_EXCEEDED` / `AVG_DELTA_E_EXCEEDED` / `P95_DELTA_E_EXCEEDED` / `CUT_WASTE_RATE_EXCEEDED` / `CRITICAL_DELTA_E_CEILING` / `SRM_RATIO_SKEW_GUARD` -> `TRIPPED_ROLLED_BACK` -> 连续健康窗口满足 `cooldown_windows` 经 `COOLDOWN_HOLD` 恢复 `ARMED_ACTIVE`。

## 4. 数值评估、分布外拒判与账本契约
- 平移 LogSumExp：`m = max(logits)`，计算 $m + \ln \sum \exp(z_i - m)$；空桶或对照组零转化显式返回诊断码 `EMPTY_BUCKET`、`ZERO_CONVERSION_CONTROL`、`DEGENERATE_ZERO_VARIANCE_UPLIFT`。
- Helmholtz 自由能：$E(x; T) = -T \cdot \operatorname{LogSumExp}(z / T)$；当 $E(x; T) > \text{threshold}$（默认 `-2.0`）或命中材料/色别/污染标签规则时，返回 `OOD_REJECTED` 并路由至 `ROUTE_TO_MANUAL_PREPRESS_QUOTE`。
- 账本链与原子导出：`ab_verdict_chain` 以 `GENESIS_HASH = 64 * "0"` 起始逐条串联 `prev_hash -> entry_hash`，导出快照经同目录临时文件 + `os.fsync()` + `os.replace()` 原子落盘。

## 5. 报价定向、规格簇分组与凭证契约
- 规格簇共组划分：归一化 `(substrate_type, sheet_format)` 相同的订单划入同一规格簇共用实验组；中小租户分组键为 `租户|簇`（`TENANT_CLUSTER`），`whale_tenants` 名单内大印厂升级为 `租户|簇|克重档|色别族`（`TENANT_SPEC_SHARD`）确定性摊入多个组。
- 分组可复现：分组哈希材料为 `salt:config_version:assignment_key`，不含 `press_order_id`；同一版本内同租户同规格换单号复查分组不变，换版后允许重洗。
- 定向硬过滤：`target_substrates` 或 `target_sheet_formats` 不符的实验规则一律不参与报价，并在回执 `excluded_rules` 中记录 `SUBSTRATE_MISMATCH` / `SHEET_FORMAT_MISMATCH` / `GROUP_NOT_TARGETED` / `RULE_DISABLED`；胜出规则写入 `targeting_hit`（命中维度与 `quote_params`）。
- 凭证幂等：正式单凭证表 `quote_vouchers` 以 `UNIQUE(tenant_id, press_order_id, config_version)` 锚定幂等，凭证号 `QVH-{version:04d}-{seq:06d}` 与哈希链 `QUOTE_VOUCHER` 条目在同一 `BEGIN IMMEDIATE` 事务内原子入账；并发或顺序重试同一正式单返回原回执并标记 `idempotent_replay=true`、`decision_status=DUPLICATE_REPLAY`，不重复入账。
- 探针单：`order_kind=PROBE`（或 `is_probe=true`）只模拟报价，回执 `voucher_id=null`、`ledger_seq_no=null`，不占用正式单凭证序号也不写台账。
- 拒判边界：规格非法（`INVALID_ORDER_REJECTED`）与 OOD 拒判（`OOD_REJECTED_MANUAL_FALLBACK`）的订单均不签发凭证；正式 OOD 单仅追加 `OOD_REJECTION` 审计链条目。
