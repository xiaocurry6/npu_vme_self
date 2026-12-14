# lane_sequencer

- **文件路径**：`hardware/src/lane/lane_sequencer.sv`（**983 行**）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：`docs/source/modules/lane/lane_sequencer.md`

## 1. 职责（一句话）

**单个 lane 内的微定序器**：接收主 sequencer 广播的 `pe_req`，把一条向量指令拆成"本 lane 的 VFU 操作"（`vfu_operation_o`）+ "本 lane 的操作数请求"（`operand_request_o`，发给 operand_requester 的多个队列），并回 `pe_resp_o.vinsn_done` 给主 sequencer。

**它不做的**：不取数据（operand_requester 取）、不算数（VFU 算）、不做跨 lane 依赖（主 sequencer 记分板 + operand_requester 做）。它就是"把一条指令翻译成本 lane 该怎么干"的那一层。

## 2. 端口 / 配置参数

- **关键参数**：`NrLanes`、`pe_req_t`、`pe_resp_t`、`operand_request_cmd_t`、`vfu_operation_t`。
- **关键输入**：`lane_id_i`（本 lane 编号，决定 vl/vstart 怎么分）、`pe_req_i`/`pe_req_valid_i`/`pe_vinsn_running_i`、`operand_request_ready_i`、`alu_ready_i`/`mfpu_ready_i`、`alu_vinsn_done_i`/`mfpu_vinsn_done_i`。
- **关键输出**：`pe_req_ready_o`/`pe_resp_o`（对主 sequencer）、`operand_request_o`/`operand_request_valid_o`（对 operand_requester，`NrOperandQueues` 个队列）、`vfu_operation_o`/`vfu_operation_valid_o`（对 VFU）、`alu_vinsn_done_o`/`mfpu_vinsn_done_o`。

## 3. 数据通路 vs 控制通路

**纯控制模块**，数据不经过。内部五个部分：

### (a) 请求寄存器 + 去重（57–124 行）

`pe_req` 从主 sequencer **广播**到所有 lane，主 sequencer 会一直保持 `pe_req_valid` 高电平直到每个 lane 都采样。lane 用一个 `fall_through_register` 锁存请求，并用 `last_id_q`/`en_sync_mask_q` **避免同一条指令被重复采样**：

```systemverilog
if (en_sync_mask_q && (pe_req_i.id == last_id_q))
  pe_req_valid_i_msk = 1'b0;   // 同 id 再来 → 屏蔽
else
  pe_req_valid_i_msk = pe_req_valid_i;
```

### (b) 操作数请求队列（126–175 行）

`operand_request`/`operand_request_valid` 不是普通 FIFO——因为请求里带 **hazard 位**，需要随主 sequencer 的 running 状态持续更新。每拍"清掉已 ready 的 + 推进新 push 的"，`lsu_ex_flush` 时清 StA/SlideAddrGenA/MaskM 三个队列。

### (c) VRGATHER FSM（177–237 行）

两态 FSM `IDLE/REQUESTING`，配合 `spill_register` 缓冲 MASKU 发来的 `vrgat_req_t`，管理 VRGATHER/VCOMPRESS 的 **MaskB 队列独占**（避免和正常指令抢 MaskB）。计数器 `vrgat_cmd_req_cnt_q` 跟踪在途请求数。

### (d) VFU 操作 + 操作数请求生成（265–953 行）——主体

一个巨型 `always_comb`，按 `pe_req.vfu` 分 case，做两件事：
1. 生成 `vfu_operation_d`（发给本 lane 的 ALU/MFPU/MaskUnit）；
2. 生成一组 `operand_request`（每个源操作数一条，发到对应操作数队列）。

**vl/vstart 的按 lane 分配**（350–362 行，核心）：

```systemverilog
vfu_operation_d.vl     = pe_req.vl / NrLanes;              // 本 lane 基本工作量
if (lane_id_i < pe_req.vl % NrLanes) vfu_operation_d.vl += 1;  // 前 vl%NrLanes 个 lane 多干一个
vfu_operation_d.vstart = pe_req.vstart / NrLanes;
```

即元素循环条带化：`element i → lane i%NrLanes`，余数分给低编号 lane。

### (e) 寄存器块（955–981 行）

标准打拍。

## 4. 上下游依赖

- **上游**：`ara_sequencer`（主 sequencer，经 `pe_req`/`pe_resp`）。
- **下游**：`operand_requester.sv`（`operand_request`）、`valu.sv`/`vmfpu.sv`/`masku`（`vfu_operation`）。
- **关键 struct**：
  - `pe_req_t`/`pe_resp_t`：`include/ara/ara_typedef.svh`。
  - `operand_request_cmd_t`：operand_requester 的操作数请求类型（含 `id/vs/eew/vl/vstart/hazard/target_fu` 等）。
  - `vfu_operation_t`：lane 内 VFU 操作类型。
  - 操作数队列名（`NrOperandQueues` 个）：`AluA`/`AluB`（ALU 两源）、`MulFPUA`/`MulFPUB`/`MulFPUC`（MFPU 三源，C 是 vd_op 累加）、`MaskB`（mask 的 vd_op / vrgather 特殊）、`MaskM`（掩码 v0）、`StA`（store 数据）、`SlideAddrGenA`（slide/index 地址生成）。

## 5. 改造点（最重要，逐条写）

| 目标 | 具体动哪一行/哪个信号/哪个 case | 备注 |
|---|---|---|
| **P2 加 VME** | ① 在 288 行的 `unique case (pe_req.vfu)` 加 `VFU_Vme` 分支，生成 VME 的 `vfu_operation_d` + `operand_request`；② VME 跨 lane 取数要复用 `start_lane`/`end_lane` 和 vl 分配约定（350–362 行）；③ **A/B 矩阵操作数若来自 VRF，可复用现有 `operand_request`（`vs` 字段）；但 C 累加器来自新的累加 Tile 寄存器（独立于 VRF），需要新增一条数据通路，不能走 `vs`/`vd_op` 的 VRF 取数路径** | VME 是**跨 lane 长延迟**，`vfu_operation` 要标"长延迟"；A/B 可参照 MulFPUA/B，**C 是新寄存器来源，不能照抄 MulFPUC（其 C=vd_op 来自 VRF）** |
| **P2 加 VME（三操作数）** | 三操作数结构（A、B、C）可参照 442–527 行 `VFU_MFpu` 的 `MulFPUA/B/C` 三队列；但注意：**MulFPUC 的 C = vd_op 来自 VRF（用 `swap_vs2_vd_op` 在 vs2/vd_op 间切换），VME 的 C = 累加器来自新的累加 Tile 寄存器（独立于 VRF），不能复用这个 swap** | VME 的 C 不是 vd_op/VRF，是新的累加寄存器；`swap_vs2_vd_op` 只适用于"两个 VRF 寄存器互换"的场景 |
| **P2 加 SFU** | SFU 是逐元素指令，照抄 `VFU_Alu` 或 `VFU_MFpu` 分支：`operand_request` 两个源 + MaskM，`vfu_operation_d` 里 op 换成 SFU 的 `ara_op_e` | SFU 无需跨 lane，改动最小 |
| **P1 去一致性 / SPM / DMA** | 不改 lane_sequencer | 访存路径的地址生成在 `vlsu/addrgen`，不在 lane_sequencer |

## 6. 坑 / 注意事项

- **去重机制（`last_id`/`en_sync_mask`，57–124 行）**：主 sequencer 会**保持 `pe_req_valid` 直到所有 lane 采样**，所以 lane 必须用 `last_id_q` 记"上次采过的指令 id"，否则同一条指令会被重复锁存、重复发射。这是读 lane 侧握手最容易漏的点。
- **`fall_through_register` 不是普通寄存器**：它是"直通"寄存器——ready 时数据一拍透传，配合 `pe_req_valid_i_msk` 实现广播握手。
- **vl 分配是"循环条带化 + 余数给低编号 lane"**（351–355 行）：`vl/NrLanes` 基础上，`lane_id < vl%NrLanes` 的多 +1。这和主 sequencer 的 `start_lane`/`end_lane` 是同一套约定（`element i → lane i%NrLanes`），改 VME 跨 lane 取数必须保持一致。
- **vstart 分配**（362 行）：`vstart/NrLanes`，注释明说"若 vstart 不能整除 NrLanes，低编号 lane 会发 mock 数据来平衡 payload"。
- **mock 操作数平衡**（多处 `vl * NrLanes != pe_req.vl → vl += 1`）：跨 lane 单元（VSTU/SLDU/MASKU）要收满 64-bit 包，所以每个 lane 的 operand_request.vl 要向上对齐到 `NrLanes` 的倍数，空 lane 补占位。store 数据（591 行）用 `lane_id_i > end_lane` 判断，mask（611 行）用 `vl*NrLanes*ELEN != pe_req.vl` 判断。
- **VRGATHER/VCOMPRESS 走 `VFU_None` + 特殊 MaskB 请求**（316–318、917–952 行）：它们的 vs2 不是从 ALU 常规路径取，而是从 MaskB 队列、由 MASKU 用 `vrgat_req_t` 逐个 idx 请求。所以 lane_sequencer 里 `VFU_None` 分支 + VRGATHER FSM（177–237 行）是配套的，读的时候要一起看。
- **reduction 的 vl==0 特例**（387、405、412 行等）：reduction 且 `vl==0` 时要把操作数替换成**中性值**（`OpQueueReductionZExt`），且 vl 至少要 1——所以一堆 `(op inside {[VREDSUM:...]})` 的条件分支。
- **`vfu_ready()`（255–263 行）**：ALU 和 MaskUnit 复用 `alu_ready_i`（因为 MASKU 的整数比较实际在 ALU 算，再 reshuffle 到 MASKU），MFPU 用 `mfpu_ready_i`。这是"VMFEQ 等掩码比较实际用 MFPU、VMSEQ 用 ALU"的体现。
- **`vfu_operation_d.vtype.vsew` 改写（347 行）**：`VMFEQ:VMSGT` 这类掩码比较的 vsew 用 `eew_vs2` 而不是 `vtype.vsew`。
