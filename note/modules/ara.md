# ara

- **文件路径**：`hardware/src/ara.sv`（684 行）
- **依赖层**：Level 5（`Bender.yml`，Ara 顶层）
- **官方文档**：`docs/source/modules/ara.md`

## 1. 职责（一句话）

Ara 的**顶层**，实现 RVV 1.0 向量处理单元：接 CVA6 的加速器接口，内部汇聚 **dispatcher（解码）+ sequencer（调度）+ N 个 lane（计算/VRF）+ VLSU/SLDU/MASKU（三个全局单元）**，统一通过 `pe_req` 总线广播、`pe_resp` 收集。也是 **P2 加 VME/SFU 的实例化位置**。

## 2. 端口 / 配置参数

**关键参数**：

| 参数 | 含义 |
|---|---|
| `NrLanes` / `VLEN` | 向量 lane 数 / 向量位宽（必须都是 2 的幂） |
| `OSSupport` | 开 MMU + fault-only-first 逻辑 |
| `FPUSupport` / `FPExtSupport` / `FixPtSupport` / `SegSupport` | 各精度/扩展开关 |
| `NrPEs = NrLanes + 4` | 处理单元总数（依赖参数，**不可改**） |
| `AxiDataWidth` / `AxiAddrWidth` + 一堆 `axi_*_t` | AXI 口位宽与类型 |

**关键端口**：

- 时钟复位：`clk_i`、`rst_ni`
- 加速器接口（对 CVA6）：`acc_req_i`（`cva6_to_acc_t`）、`acc_resp_o`（`acc_to_cva6_t`）
- AXI 访存：`axi_req_o`、`axi_resp_i`（**就是 VLSU 的 AXI 口直接引出**）
- DFT：`scan_enable_i` / `scan_data_i` / `scan_data_o`

## 3. 数据通路 vs 控制通路

**控制通路**（指令生命周期，两个关键 struct 定义在本文件）：

```
CVA6 ── acc_req ──> i_dispatcher（解码，维护 vl/vtype/vstart 等向量 CSR）
                        └─ ara_req_t ──> i_sequencer（记分板 + 依赖 + 广播）
                                             └─ pe_req_t ──> 所有 PE（lane×N + VLSU + SLDU + MASKU）
                                             <─ pe_resp_t ── 各 PE 完成
                        <─ ara_resp_t ── i_sequencer（标量结果/异常）
CVA6 <── acc_resp ── i_dispatcher
```

**数据通路**（三条，都从 lane 的 VRF 出发）：

```
lane (VRF 切片) ── stu_operand ──> VLSU（存）
                ── sldu_addrgen_operand ──> SLDU / addrgen
                ── masku_operand ──> MASKU（掩码/vrgather）
VLSU ── ldu_result ──> lane（载回写 VRF）
```

- **`ara_req_t`**（第 85-160 行）：dispatcher→sequencer 的请求，含 `op`（`ara_op_e`）、`vs1/vs2/vd`、`vm`、`scalar_op`、`stride`、`vl/vstart/vtype`、`token`。
- **`ara_resp_t`**（第 162-174 行）：sequencer→dispatcher 的响应，含 `resp`（标量结果）、`exception`、`fof_exception`、`exception_vstart`。
- **PE 索引**：`[0..NrLanes-1]` 是各 lane，`NrLanes+OffsetLoad/Store/Mask/Slide` 是 VLDU/VSTU/MASKU/SLDU（偏移枚举在 `ara_pkg.sv:374`）。

## 4. 上下游依赖

- **上游**：`ara_system`（例化它，传 `acc_req` 并收 `acc_resp`、接 AXI）。
- **下游**：`ara_dispatcher`、`ara_sequencer`、`lane`（×NrLanes）、`vlsu`、`sldu`、`masku`。
- **关键 struct**：`ara_req_t` / `ara_resp_t`（本文件定义）、`pe_req_t` / `pe_resp_t`（`ara_pkg.sv`）。

## 5. 改造点（最重要，P2 的主战场）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 VME 执行体** | ① 在 `ara.sv` 新增跨 lane 执行体（仿 `i_sldu`/`i_masku`，都是 all-to-all）；② `NrPEs` 从 `NrLanes+4` 改成 `NrLanes+5`；③ sequencer 的 `vfu()`/`target_vfus()` 加 VFU 类别；④ dispatcher 解码 `vtfmm/vtmmu/vtmms`（语义 `mtd += vs2ᵀ×vs1`，宽外积，K 深 KMAX=32/SEW≤4） | 操作数 A/B 从**向量寄存器组**读（跨 lane all-to-all），累加结果写**专用 tile**；不是 lane 内单元 |
| **P2 加 SFU** | 在 `gen_lanes` 的 `lane` 内部加功能单元（lane.sv 的 `vector_fus_stage` 旁，仿 `vmfpu`/`valu`） | SFU 逐元素、无跨 lane 依赖，所以是**lane 内单元**，硬件代价小 |
| **P2 加专用累加器 tile** | VME 新增**专用 tile 累加器状态**（TEW=32 时 4 块 mt0/mt4/mt8/mt12，TE×TE 方形），在 `ara.sv` 实例化 tile 寄存器文件 | **Zvt 核心：累加器独立于 VRF**，是新增架构状态（非复用向量寄存器）；TE 是硬件参数，4 ≤ TE ≤ VLEN/4 |
| **P2 加 mtype CSR + 配置/搬运指令** | dispatcher 维护新增 `mtype` CSR（0xC23：tm/tk/mtwiden，tn 由 vl 推导），解码 `msettm/msettn/msettk/msetmtype/msetmtypei`（类比 vsetvl）及搬运 `vtmv.v.t/vtmv.t.v`、`vtle/vtse`、`vtzero`；`mstatus[30:29]` 加 MS 字段 | tile 经 TSS 行/列切换兼作转置缓冲；VME 相对 RVV 的全新增量 |
| **P1 SPM/DMA** | 本模块**不直接改**（在 ara_soc/ara_system）；但 `AxiDataWidth` 要满足 VME 访存带宽需求时可能要调 | VLSU 的 AXI 口就是本模块 AXI 口 |

## 6. 坑 / 注意事项

- **`NrPEs` 注释是错的**：第 43-44 行注释写 "NrLanes + 3 processing elements"，但代码是 `NrPEs = NrLanes + 4`（lane×N + VLDU + VSTU + SLDU + MASKU）。**加 VME 时记得 +5，别被注释带偏**。
- **"Ariane" = CVA6**：文件头 "interfacing with Ariane"、信号 `acc_req_i` 都指 CVA6（旧名），不是另一个核。
- **所有 PE 统一走 `pe_req` 广播总线**：sequencer 把 `pe_req` 同时广播给 lane 和 VLSU/SLDU/MASKU，靠 `pe_req_ready`（每 PE 一位）做反压。**加 VME 时要决定它是"第 5 个全局 PE"（接 pe_req 广播）还是别的方式**——这是 VME 设计第一个要想清的问题。
- **VRF 按 SLEN=64bit 条带化分布在各 lane**（`ara_pkg.sv:378` 有图）：跨 lane 取数必须重排。VME 外积要跨 lane 取操作数，这套 striping + SLDU/MASKU 的 all-to-all 就是直接参照。
- **MMU 是共享 CVA6 的**：`OSSupport=1` 时，VLSU 通过 `acc_mmu_*` 接口回 CVA6 的 MMU 做 sv39 翻译；`en_ld_st_translation` 控制（第 553 行）。关掉 OS 支持这条路径就接死 '0。
- **断言区**（第 664-682 行）：`NrLanes` 必须是 2 的幂、`VLEN` 是 2 的幂、`NrLanes ≤ MaxNrLanes`、`VLEN ≥ ELEN`。改配置时这些先报警。
- **scan 链**：`scan_data_i` 接 '0、`scan_data_o` 悬空未用，纯 DFT 占位，仿真不用管。
