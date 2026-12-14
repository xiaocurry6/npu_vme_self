# 单 Tile VME · GEMM Roofline

本目录已实现 [分析计划](../../plan/GEMM_Roofline分析计划.md) §7.3 第 01–06 步。第 01 步基准覆盖 32³ 的 K 并行度、32 × 32 × 64 的部分和与 §4.4 的 64 × 64 输出块输入复用。所有带宽均为解析需求，未测硬件吞吐。

本轮 `gemm_20261214_r01` 第 01 步的 [报告](reports/gemm_20261214_r01/01_基准算例.md)、[图表](figures/gemm_20261214_r01/01_reference.png)、[回归数据](results/gemm_20261214_r01/01_reference.csv)、[K 段计数](results/gemm_20261214_r01/01_segments.csv) 和 [运行记录](results/gemm_20261214_r01/01_manifest.json) 可直接查阅。

第 02 步计算阵列上界和指令形状损失。可查阅 [报告](reports/gemm_20261214_r01/02_阵列计算上界.md)、[图表](figures/gemm_20261214_r01/02_array.png)、[整层数据](results/gemm_20261214_r01/02_array.csv)、[指令形状](results/gemm_20261214_r01/02_shapes.csv) 和 [运行记录](results/gemm_20261214_r01/02_manifest.json)。

第 03 步计算 DMA 有效载荷、最低平均带宽与 SPM 工作集。可查阅 [报告](reports/gemm_20261214_r01/03_DMA与工作集.md)、[图表](figures/gemm_20261214_r01/03_dma.png)、[整层汇总](results/gemm_20261214_r01/03_dma.csv)、[缓冲区间](results/gemm_20261214_r01/03_buffers.csv) 和 [运行记录](results/gemm_20261214_r01/03_manifest.json)。

第 04 步核对 Ara RTL 并分开计算 SPM、Ara、VRF 与阵列的带宽需求。可查阅 [报告](reports/gemm_20261214_r01/04_SPM读写与内部供数.md)、[图表](figures/gemm_20261214_r01/04_traffic.png)、[整层汇总](results/gemm_20261214_r01/04_traffic.csv)、[请求窗口](results/gemm_20261214_r01/04_windows.csv) 和 [运行记录](results/gemm_20261214_r01/04_manifest.json)。

第 05 步对 FP16 主场景做容量与带宽双向筛选。可查阅 [报告](reports/gemm_20261214_r01/05_分块与容量选择.md)、[热力图](figures/gemm_20261214_r01/05_tiling_heatmap.svg)、[边界表](results/gemm_20261214_r01/05_bounds.csv)、[候选表](results/gemm_20261214_r01/05_shortlist.csv) 和 [运行记录](results/gemm_20261214_r01/05_manifest.json)。

第 06 步在相同总容量下比较单端口多 Bank 和单 Bank 对照。可查阅 [报告](reports/gemm_20261214_r01/06_SRAM组织初筛.md)、[图表](figures/gemm_20261214_r01/06_sram.png)、[组织结果](results/gemm_20261214_r01/06_sram.csv)、[交接候选](results/gemm_20261214_r01/06_candidates.csv)和[运行记录](results/gemm_20261214_r01/06_manifest.json)。

## 环境与复现

从仓库根目录进入 `analysis/roofline/`，在源码树运行。Python 版本要求与依赖见 [pyproject.toml](pyproject.toml)。本轮使用 Python 3.11.3、PyYAML 6.0、Matplotlib 3.7.1、NumPy 1.24.3（绘图库依赖）和 pytest 7.3.1。新环境可执行以下命令安装依赖。

```bash
cd analysis/roofline
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install '.[test]'
```

### 第 01 步

单独跑测试，或从本轮配置快照完整复跑第 01 步。实验入口会自动再跑一次测试并保存输出。省略 `--run-id` 自动生成时间编号。

```bash
python3 -m pytest -q tests/test_step01.py
python3 -m experiments.step01 --config results/gemm_20261214_r01/01_config.yaml
```

- [baseline.yaml](configs/baseline.yaml) 给出全部有效参数。每个 `case` 与 `defaults` 合并，所有编号、单位、固定参数和三组单因素对照由 [config.py](models/config.py) 核对。第 01 步只接受这六个手算点，防止在改变工作负载后沿用原期望值。
- [手算输入](tests/hand_step01.csv) 为独立常量。[reference_cases.py](tests/reference_cases.py) 逐元素计数，按目标利用率换算周期与带宽。原始指标用整数或 Decimal 比较，画图时才转浮点数。单独执行 pytest 不会改写结果。
- 用 `--run-id <新编号>` 显式命名一轮实验。同一轮后续步骤沿用该编号。同一步已有产物时拒绝覆盖。若比较或测试失败，入口返回非零，查看 `01_manifest.json` 中的差异、`01_tests.txt` 与对应配置和手算行。
- 后续回归从同一轮的 `01_config.yaml` 和 `01_reference.csv` 读取精确值。查表主键为 `(run_id, case_id, metric)`。每次比较前先检查运行记录中 `checks.passed` 为真。

### 第 02 步

从同一轮的 `01_manifest.json`、`01_config.yaml`、`01_reference.csv` 读取第 01 步交接数据，并校验运行编号、验收状态和文件摘要。计算模型见 [tiling.py](models/tiling.py) 和 [array.py](models/array.py)。不需要重新运行已完成的第 01 步。

```bash
# 在本轮已有结果上单独运行测试，重新计算并逐字节核对三份 CSV
ROOFLINE_RUN_ID=gemm_20261214_r01 python3 -m pytest -q tests/test_step02.py

# 指定另一个已完成第 01 步、尚未生成第 02 步结果的 run_id
python3 -m experiments.step02 --config configs/array.yaml --run-id "${RUN_ID}"
```

[扫描配置](configs/array.yaml) 使用 32³ 分块、方案 A。入口按同一轮的第 01 步配置继承 Ara、单位、布局、缓冲副本数，写入快照。也可用本轮的 `02_config.yaml` 作为 `--config` 输入。实验入口自动测试，原始数据与独立回归有差异或测试失败时返回非零。

### 第 03 步

[入口](experiments/step03.py) 核验同一轮的两份运行记录、01 配置与回归数据、02 配置与整层预算和指令形状。固定 64³ 分块重新验证 16 条预算。[DMA 模型](models/dma.py) 记录输入和最终输出，[工作集模型](models/working_set.py) 按逻辑区间分配和释放副本。[扫描配置](configs/dma.yaml) 定义主分块与小例。快照还保留前两步传入的参数及区间假设。

```bash
# 使用已有结果复核 6 份 CSV，不写入结果目录
ROOFLINE_RUN_ID=gemm_20261214_r01 python3 -m pytest -q tests/test_step03.py

# RUN_ID 指向已完成第 01、02 步且没有第 03 步结果的轮次
python3 -m experiments.step03 --config configs/dma.yaml --run-id "${RUN_ID}"
```

### 第 04 步

[入口](experiments/step04.py) 从同一轮的第 02、03 步读取已校验的指令形状、周期预算、搬移和区间。[流量模型](models/traffic.py) 生成四类事件，按边界统计同时段需求。[供数模型](models/feed.py) 计算 Ara 有效载荷、VRF 字粒度与阵列入口。正式运行还会按 [Ara 配置](configs/ara.yaml) 核对源码提交和所引用文件的工作区状态。

```bash
# 从本轮快照复算并逐字节比较五份 CSV，不改写数据
ROOFLINE_RUN_ID=gemm_20261214_r01 python3 -m pytest -q tests/test_step04.py

# RUN_ID 为已完成第 02、03 步且尚无第 04 步产物的轮次
python3 -m experiments.step04 --config configs/ara.yaml --run-id "${RUN_ID}" --ara-root /home/robe/npu_vme/ara
```

### 第 05 步

[入口](experiments/step05.py) 根据[扫描范围](configs/sweep.yaml)分批遍历第 03 步的规则 FP16 主场景。[模型](models/roofline.py) 调用前序的分块、计算、搬移、工作集和供数模型。使用同轮 01–04 配置与原始数据交叉验证。运行前保留约 100 MiB 可用空间。结果按轮次保存，同一步拒绝覆盖。

```bash
# 在本轮正式产物上做只读校验
ROOFLINE_RUN_ID=gemm_20261214_r01 python3 -m pytest -q tests/test_step05.py

# RUN_ID 为已有第 01–04 步且尚无第 05 步产物的轮次
python3 -m experiments.step05 --config configs/sweep.yaml --run-id "${RUN_ID}"
```

### 第 06 步

[入口](experiments/step06.py) 核验第 05 步清单、配置、候选、整层流量和窗口。[SRAM 模型](models/sram.py) 按[配置](configs/sram.yaml)检查等容 Bank 的整数深度，比较整层、输出块及窗口的理想服务能力。独立[测试](tests/test_step06.py)核对逐窗口读写量、端口约束和导出结果。

```bash
# 复核已有同轮的四份 CSV
ROOFLINE_RUN_ID=gemm_20261214_r01 python3 -m pytest -q tests/test_step06.py

# RUN_ID 为完成第 05 步且尚无第 06 步产物的轮次
python3 -m experiments.step06 --config configs/sram.yaml --run-id "${RUN_ID}"
```

## 产物

| 路径，其中 R 为 run_id | 内容 |
|---|---|
| `results/R/01_config.yaml`、`01_hand.csv` | 生效配置和手算表快照 |
| `results/R/01_segments.csv` | 22 行 K 段的枚举计数 |
| `results/R/01_reference.csv` | 6 个输出块算例，每例 22 项指标 |
| `results/R/01_tests.txt`、`01_manifest.json` | 测试记录、命令、版本、输入与产物的 SHA-256、校验状态 |
| `figures/R/01_reference.png` | 从回归 CSV 生成的三组对照图 |
| `reports/R/01_基准算例.md` | 口径、手算过程、逐项差异、限制和交接输入 |
| `results/R/02_config.yaml`、`02_manifest.json`、`02_tests.txt` | 生效配置、输入与产物清单、测试输出 |
| `results/R/02_array.csv` | 120 组配置 × 2 档目标，按整层统计 |
| `results/R/02_shapes.csv` | 148 组指令形状，按形状记录单条开销与出现次数 |
| `results/R/02_regression.csv` | 第 01 步 6 个输出块的 24 项回归比较 |
| `figures/R/02_array.png`、`reports/R/02_阵列计算上界.md` | 主扫描和 4 类形状损失对照 |
| `results/R/03_config.yaml`、`03_manifest.json`、`03_tests.txt` | 生效配置、输入与产物清单、测试输出 |
| `results/R/03_dma.csv`、`03_blocks.csv` | 16 条主场景与 7 条对照的整层结果和对应输出块记录 |
| `results/R/03_events.csv`、`03_segments.csv` | DMA 搬移记录、分段和复用关系 |
| `results/R/03_buffers.csv` | 各副本的分配、复用、释放与紧凑大小 |
| `results/R/03_regression.csv` | 与 01 的 6 个输出块比较，共 30 项 |
| `figures/R/03_dma.png`、`reports/R/03_DMA与工作集.md` | 带宽下限、逻辑存活图、对照和交接 |
| `results/R/04_config.yaml`、`04_tests.txt`、`04_manifest.json` | 生效配置、测试输出、输入与产物摘要 |
| `results/R/04_traffic.csv` | 64 个主场景和 28 个对照，按整层计算 |
| `results/R/04_blocks.csv`、`04_phases.csv` | 8,230 个输出块记录与 188 个阶段记录 |
| `results/R/04_windows.csv`、`04_intervals.csv` | 34,286 条请求与 8,912 个时段，按 16 组逻辑时间轴共享 |
| `figures/R/04_traffic.png`、`reports/R/04_SPM读写与内部供数.md` | 复用对比、带宽需求、RTL 依据与待校准项 |
| `results/R/05_config.yaml`、`05_tests.txt`、`05_manifest.json` | 生效配置、测试记录、输入与产物摘要 |
| `results/R/05_scan.csv`、`05_profiles.csv` | 184,320 条决策、13,120 组共用的合法执行参数及强度 |
| `results/R/05_bounds.csv`、`05_shortlist.csv` | 384 项双向查询、402 条选择记录 |
| `results/R/05_windows.csv`、`05_regression.csv` | 323 个代表点的窗口、468 项前序数据对照 |
| `figures/R/05_tiling_heatmap.svg`、`reports/R/05_分块与容量选择.md` | 固定条件热力图、容量与带宽选择依据 |
| `results/R/06_config.yaml`、`06_tests.txt`、`06_manifest.json` | 生效配置、测试记录、输入和产物摘要 |
| `results/R/06_sram.csv`、`06_candidates.csv` | 5,025 个容量与组织组合，1,676 个交接候选 |
| `results/R/06_windows.csv`、`06_access.csv` | 32,715 条分组窗口记录和 48 条独立访存校验 |
| `figures/R/06_sram.png`、`reports/R/06_SRAM组织初筛.md` | 端口通过数、窗口余量、等峰值比较及局限 |

## 数据字典

### 第 01 步

`01_reference.csv` 中的 `scope=output_block` 表示一个输出块覆盖全部 K。前两组恰好覆盖整层。后两行配置仅取大矩阵中的一个块。未采集单拍数据。

| 字段或 metric | 定义 |
|---|---|
| `run_id, case_id, parent_case_id` | 轮次、算例、对应对照组编号。空父编号表示组内基准。 |
| `M,N,K`、`M_b,N_b,K_b` | 整层尺寸、分块尺寸，单位为元素个数。这里每个分块都是完整块。 |
| `precision, input_B, output_B` | 输入与累加精度、每个输入与输出元素的字节数。 |
| `D, P_K, TE, KMAX, utilization_pct` | 方阵边长、每输出位置 K 并行度、矩阵 tile 边长、单指令 K 上限、目标利用率百分数。 |
| `strategy, ab_loads` | A 沿完整 K 常驻，B 在段间将 C 暂存到 SPM。每段 A、B 各从 SPM 装载 `ab_loads` 次。 |
| `copies_A, copies_B, copies_C, extra_B` | 预留副本数及额外字节。未指定 Bank、端口和物理容量档。 |
| `metric, unit, hand, enumerated, delta` | 指标、单位、手算值、枚举或由计数换算的值、后者减手算值。 |
| `segments, mac, peak_mac_per_cycle, target_mac_per_cycle, budget_cycles` | 段数、有效 MAC、峰值与目标 MAC/周期、预算周期。 |
| `dma_in_B, dma_out_B, dma_B` | 外存搬入、搬出、两向有效载荷之和。 |
| `ab_load_B, partial_read_B, partial_write_B, final_write_B` | Ara 读取 A/B、恢复部分和、暂存部分和、写最终 C。 |
| `ara_load_B, ara_store_B` | Ara 从 SPM 读出、写入 SPM 的总字节。 |
| `spm_read_B, spm_write_B, spm_total_B` | SPM 读为 Ara 装载和 DMA 搬出，写为 DMA 搬入和 Ara 存储，合计为读加写。 |
| `spm_reserved_B` | 按每份最大尺寸预留的 SPM 字节数，除以 1024 得 KiB。 |
| `dma_B_per_cycle, spm_read_B_per_cycle, spm_write_B_per_cycle, spm_total_B_per_cycle` | 相应字节数除以同一个输出块周期预算，单位 B/周期。 |

`01_segments.csv` 的 `scope=k_segment`。每个 `(run_id, case_id, k_start)` 对应一段 `[k_start,k_stop)`。其中 `dma_a_B, dma_b_B` 为 DMA 分别搬入的 A、B，`load_a_B, load_b_B` 为 Ara 分别装载的 A、B。其余列与上表同名字段含义相同，统计范围限于该段。零表示该事件未发生。

### 第 02 步

- `02_array.csv` 的主键为 `(run_id, case_id)`，`parent_case_id` 指向同目标的单因素对照。每个 `config_id` 对应两个目标，两行表示同一整层运算。按 `(run_id, config_id)` 与 `02_shapes.csv` 关联时先选定一个目标，防止重复求和。
- `scenario` 取 `main`（1024³）、`m1`、`k513`、`d_gt_te`、`pk_gt_kmax`。后三种数值对照分别令 K=513、D=32 且 TE=16、P_K 超过该精度的 KMAX。维度、策略、缓冲、目标利用率字段与第 01 步含义一致。SEW 和 VLEN_bit 以 bit 计，LMUL 为每个操作数每行的寄存器组大小。
- `scope=layer` 记录 `instructions` 条指令的合计。形状表的 `scope=instruction`，`tm,tn,tk` 为实际长度，`count` 为出现次数。形状表中的 `mac,ideal_cycles,mn_idle_slots,k_idle_slots` 均为单条数值。各项分别乘 `count` 再相加还原整层的有效 MAC、理想周期、空闲输出位置的槽数和有效输出位置上的 K 空闲槽数。
- `u_mn,u_k,utilization` 为 0 到 1 的比值。总槽数等于 `ideal_cycles × peak_mac_per_cycle`。先扣除 M/N 空闲槽，再统计剩余槽位的 K 利用率。两者之积为整体利用率。精确的 `shape_mac_per_cycle` 可用整数 `mac / ideal_cycles` 重建。
- `peak_mac_per_cycle, shape_mac_per_cycle, target_mac_per_cycle` 分别表示理论峰值、指令形状上界及目标吞吐。`budget_cycles` 为相对目标的原始周期预算。即使 `shape_limited=True` 仍保留预算。只有 `shape_reachable=True` 时形状上界才允许该目标。`loss_reason` 记录产生空闲的原因，有空闲仍可能达到 80%。
- `02_regression.csv` 中 `parent_case_id` 指向第 01 步原始编号，`scope=output_block`，`delta=step02−step01`。不合并整层与输出块统计。

### 第 03 步数据字典

所有表先用 `run_id` 限定轮次。主场景各阵列及利用率目标共用 `trace_id=main` 的逻辑事件和区间。按一次完整的 trace 统计载荷，避免跨算例重复累计。逻辑段编号 `epoch` 从 1 开始，0 为首次预取，最后一段之后另留一段搬出。坐标和事件编号从 0 开始。所有区间与带宽都未经逐周期测量。

| 表 | 字段与关联规则 |
|---|---|
| `03_dma.csv` | 每个 `case_id` 一行。主场景用 `step02_case_id` 关联原预算，`parent_case_id` 指向 03 的单因素对照。`order` 为外层到内层遍历顺序，`keep` 为跨块或跨组保留完整 K 的输入。 |
| 整层流量 | `dma_a_B,dma_b_B` 分别计入 A、B 输入。`dma_B=dma_in_B+dma_out_B`。`independent_B` 为 §4.2 的独立块基线，`dma_delta_B` 为实际枚举减基线。`mac_per_B` 为计算强度，`*_B_per_cycle` 按同范围字节数除以 `budget_cycles`。 |
| 整层容量 | `slot_A_B,slot_B_B,slot_C_B` 为每份最大有效大小。`spm_reserved_B` 按全部副本预留，`spm_peak_B` 按同时占用的槽位大小计峰值，`peak_epoch` 为首次达到峰值的段。 |
| `03_blocks.csv` | 以 `case_id,block_id` 区分输出块，含完整 K。保留输入的搬入量归到首次使用的块，命中块不重复计量。 |
| `03_segments.csv` | 以 `trace_id,epoch` 区分 K 段。记录 `block_id,group_id`、起点与有效尺寸。`event_A,event_B` 指向搬入编号，`hit_A,hit_B` 表示复用。`event_C` 仅在输出块最后一段填写。B 的一条记录汇总段内所有输出子块，C 逐组记录。 |
| `03_events.csv` | 以 `trace_id,event_id` 区分有效载荷事件。方向 `in/out` 表示 DDR 搬入或搬出。`row0,col0,rows,cols` 依 K×M、K×N、M×N 布局计元素。`first_epoch,last_epoch` 对输入表示首次和末次消费，对 C 表示首次写入与全部写完。`charge_epoch` 将 `payload_B` 归到输入首次使用段或最终 C 完成段。 |
| `03_buffers.csv` | 以 `trace_id,allocation_id` 关联事件。保留面板的多段事件共用一次分配。`slot` 为轮换副本，`previous_allocation_id` 为同一副本的前一次分配。区间为 `[alloc_epoch,release_epoch)`，`first_use_epoch,last_use_epoch` 按输入消费或 C 写入计。`valid_B,slot_B,row_stride_B` 分别为有效载荷大小、槽位紧凑大小与无填充行距。 |
| `03_regression.csv` | `parent_case_id` 关联 01 的输出块。比较输入、输出、总量、静态预留与带宽，`delta=step03−step01`。 |

### 第 04 步数据字典

先选定 `run_id` 和 `04_traffic.csv` 的一条 `case_id`。用 `spm_case_id` 关联块与阶段，用 `window_set` 关联窗口与时段。两种 VRF 读取方式共享 SPM 数据，同一轨迹与装载方式的逻辑窗口也只保存一份。跨算例汇总时避免重复计量。

| 表与字段 | 含义 |
|---|---|
| `04_traffic.csv` | `step03_case_id` 关联上步预算，`parent_case_id` 关联对照。按四个矩阵 tile 复用输入或各自装载，对应 `spm_mode=reuse/reload`。指令内局部保留或仅广播，对应 `vrf_mode=local/broadcast`。各流量字节数沿用第 01 步定义。 |
| Ara 和 VRF | `ara_*_over_port` 比较平均装载、存储、串行合计与 16 B/周期。VRF 输入写入只计 A/B。`vrf_read_B` 计有效读取，`vrf_word_read_B` 将每个独立切片按 32 B 向上取整。`vrf_word_rw_over_limit` 比较读写合计与全部单端口 Bank 的结构上限。 |
| 局部缓冲与阵列 | `local_stage_B` 为一条指令的输入暂存量。`array_input_B` 计阵列入口的有效输入。`array_peak_B_per_cycle` 按满阵列计算，`array_active_peak_B_per_cycle` 按实际形状计算。 |
| `04_blocks.csv`、`04_phases.csv` | 按 `block_id` 汇总完整 K。阶段按 `phase` 区分预取、计算装载、恢复、暂存、最终写回和搬出。同阶段相同起止时间合为一个窗口，`active_cycles` 累计这些窗口的时长。不同阶段可以重叠。 |
| `04_windows.csv` | `window_id` 在每条时间轴内从 0 编号。SPM 视角下 `source,direction,action` 记录来源、读写和动作。`epoch,group_id` 指逻辑段和组，−1 表示未分组。`allocation_id,slot,prior_allocation` 关联第 03 步缓冲区及同槽前次分配的释放约束。 |
| 请求与依赖 | `offset_B` 相对分配起点，`row_stride_B` 为行距，`length_B=rows×row_B×repeat`。Ara 的 `ara_vector_B,ara_vectors,ara_ideal_beats` 为行片段字节数、向量数及理想总拍数。`depends_on` 用竖线分隔前驱窗口号，`compute_dependency` 标记应先完成的计算段号和组号。`dma_event_id` 关联原输入或最终 C 事件。 |
| 时间换算 | 半开区间 `[start_tick,end_tick)` 的两端乘所选整层行的 `cycles_per_tick` 即为周期边界。一段等分 8 份，首个预取从 0 开始。`ref_*` 按 `ref_case_id` 的 8×8、P_K=2、80% 预算计算。 |
| `04_intervals.csv` | 在所有边界切分后，`active` 列出同时活跃的动作。`*_B_per_tick` 除以所选行的 `cycles_per_tick` 得 B/周期。整层 `max_*_B_per_cycle` 按各时段分别取最大值。`offered_*_B` 假定每类同拍各请求一笔，`one_per_source_B` 限制每个来源一笔。均未模拟实际仲裁。 |

### 第 05 步数据字典

先按 `run_id` 选择轮次。用 `05_bounds.csv` 选目标，再由 `case_id` 找到原始决策和窗口，按 `profile_id` 关联强度。一个点可能同时满足多种筛选目的，窗口只保留一份。

| 表与字段 | 含义 |
|---|---|
| `05_scan.csv` | 一行固定负载、精度、M/N/K 分块、TE、策略、阵列、目标、副本和 DMA 档。`parent_case_id` 回到一个因素的基准。副本 `copies` 依次为 A/B/C 数量。`keep=AB` 仅在方案 C 中保留整个输入面板。 |
| 平均判定 | `dma_eff` 是供给档，`dma_B_per_cycle` 是需求。`P_roof,u_roof,bottleneck` 表示已知速率约束下的计算上界、相对峰值比例、并列限制项。`reason` 用竖线合并违反项，`capacity` 指超过最大档，`residency` 指 A 超出四块 tile，此时不生成流量。 |
| 容量与状态 | `spm_reserved_B,spm_peak_B` 为预留与逻辑存活峰值。`first_fit_KiB` 为仅按容量可容纳的最小档。`pass_64` 至 `pass_512` 分别检验各档的容量及平均速率。`analytical_only` 表示至少一档满足必要条件。 |
| `05_profiles.csv` | 相同分块、复用、算力与目标共享载荷。`block_*` 是单个完整 K 输出块，`blocks` 表示重复数。各路径流量为整层总量，除以重复数得到单块量。强度 `*_mac_per_B` 与需求 `*_B_per_cycle` 在两个范围相同。`*_roof` 的单位为 MAC/周期。`matrix_tile_B,local_stage_B` 不占用 SPM。 |
| `05_bounds.csv` | `subset` 为不限副本、221 或 222。按 `kind=min_capacity` 时 `fixed` 为 DMA 档，返回最小 KiB。按 `min_dma` 时固定 KiB，返回连续 B/周期。`no_solution` 表示没有解，`outside_grid` 表示连续需求超过档位。 |
| `05_shortlist.csv` | `selection_id` 为选择记录号。`kind` 区分极值、临界、反例及对照，`capacity_KiB` 为复核容量档。保留原扫描判定和窗口峰值。`compute_budget_share` 为示例窗口中留给计算的时间比例。`window_*_exceeds` 标记该假设下的风险。 |
| `05_windows.csv` | `scope=three_blocks` 记录含启动和排空的连续三块，`periodic_block` 为闭合首尾的一块稳态示例。`interval_id` 在每个算例内从 0 编号。起止 tick 乘 `cycles_per_tick` 得周期预算，`*_B_per_tick` 除以同一比例得 B/周期。请求量沿用第 04 步口径。 |
| `05_regression.csv` | `step,parent_case_id,metric` 指来源步骤、算例和指标。`delta=actual−expected`。 |

### 第 06 步数据字典

按 `run_id` 限定轮次。第 05 步的同一编号可能有不同容量档。一组容量和算例的多次选择会合并记录。

| 表与字段 | 含义 |
|---|---|
| `06_sram.csv` | `case_id` 由上一步编号、容量档和组织组成。`parent_case_id` 指向单因素对照，`step05_case_id,selection_ids` 关联上步原始编号及选择记录。多编号以竖线分隔。 |
| 宏参数 | `bank_B,depth_words,allocation_B` 为单 Bank 字节容量、字深度和分配粒度。`capacity_margin_B` 只扣除预留总量。`direction_peak_B_per_cycle` 为单方向峰值，`peak_B_per_cycle` 为聚合峰值。 |
| 供需与端口 | `avg_margin_B_per_cycle,window_margin_B_per_cycle` 为平均、最忙窗口的端口余量。1RW 按同一时段合计，1R1W 取读写中较紧的一侧。`avg_min_banks,window_min_banks` 为按速率求出的理论最少数。`*_service_cycles_lb` 为理想均衡下的发出周期下界。`max_offered_*_B` 为原始单拍请求上界。 |
| `06_windows.csv` | 用 `step05_case_id,organization,group_id` 标识窗口组，不同容量可共享相同的端口核算。`interval_ids` 对应上一步原始区间，`occurrences` 表示重复次数。每行读写量、周期及端口判定均按一次出现计算。`worst_group_id` 从组织表指向最小余量窗口组。 |
| `06_candidates.csv` | `eligible` 要求前序、容量、平均及窗口检查通过。`handover` 标出保留理由。`primary` 优先复核，`review` 带有 `upstream_risks` 的上游假设风险。没有实际地址和冲突测量。 |
| `06_access.csv` | 单个连续读写请求的字内偏移、长度、读写字次数以及未满写字数。关闭字节写使能时为每个不完整写字增加一次读。未并入整层流量。 |

## 复核已保存的结果

以下命令检查本轮输入和产物的 SHA-256、Markdown 本地链接，并从配置与手算表快照重新枚举，用临时目录逐字节比对两份数据 CSV。若源码或输入文档后来修改过，输入摘要会提示对应的变化。

```bash
python3 - <<'PY'
import json, re
from pathlib import Path
from tempfile import TemporaryDirectory
from experiments.common import fingerprint, read_csv, write_csv
from experiments.step01 import compare, load_config

run = 'gemm_20261214_r01'
base = Path('results') / run
manifest = json.loads((base / '01_manifest.json').read_text())
assert manifest['checks']['passed']
for group in ('input_sha256', 'artifact_sha256'):
    for path, digest in manifest[group].items():
        assert fingerprint(Path(path)) == digest, path
    print(group, len(manifest[group]), 'OK')
for md in [Path('README.md'), Path('reports') / run / '01_基准算例.md']:
    for link in re.findall(r'\]\(([^)]+)\)', md.read_text()):
        assert (md.parent / link.split('#')[0]).is_file(), link
    print(md, 'links OK')
_, cases = load_config(base / '01_config.yaml')
segments, rows = compare(run, cases, read_csv(base / '01_hand.csv'))
assert len(rows) == len({(r['case_id'], r['metric']) for r in rows}) == 132
assert all(r['delta'] == 0 for r in rows)
with TemporaryDirectory() as tmp:
    for name, data in [('01_segments.csv', segments), ('01_reference.csv', rows)]:
        path = Path(tmp) / name
        write_csv(path, data)
        assert path.read_bytes() == (base / name).read_bytes()
        print(name, len(data), 'OK')
PY
```
