# operand_queues_stage

- **文件路径**：`hardware/src/lane/operand_queues_stage.sv`（335 行）
- **依赖层**：Level 2（`Bender.yml`，含 Level 1 的 `operand_queue`）
- **官方文档**：`docs/source/modules/lane/operand_queues_stage.md`

## 1. 职责（一句话）

例化 lane 内**所有 9 个操作数队列（operand_queue）**，把 VRF 读出的操作数**按功能单元缓冲、分发**给各 VFU（ALU/MFPU/STU/SLDU-addrgen/MASKU）。是 lane 数据流里"取数（operand_requester）"和"算数（vector_fus_stage）"之间的**解耦缓冲层**。

## 2. 端口 / 配置参数

**关键参数**：`NrLanes` / `VLEN` / `FPUSupport` / `operand_queue_cmd_t`（队列命令类型）。

**关键端口**：

- 对 **VRF**：`operand_i[NrOperandQueues-1:0]` + `operand_valid_i`（读出的操作数，按队列号路由）
- 对 **operand_requester**：`operand_issued_i`（哪些已发射）、`operand_queue_ready_o`（各队列就绪）、`operand_queue_cmd_i`/`valid_i`（队列命令）
- 对 **VFU 输出**：
  - `alu_operand_o[1:0]`（ALU 2 个操作数）
  - `mfpu_operand_o[2:0]`（MFPU 3 个操作数）
  - `stu_operand_o`（STU 存数操作数）
  - `sldu_addrgen_operand_o` + `target_fu_o`（SLDU/addrgen 操作数 + 目标 FU 标记）
  - `mask_operand_o[1:0]`（MASKU 2 个操作数）
- 其它：`lsu_ex_flush_i/o`（store 异常 flush）、`mask_b_cmd_pop_o`（经 lane 打拍后送 lane_sequencer）、`sldu_addrgen_cmd_pop_o`（送 lane 内共享通道仲裁器）

## 3. 数据通路 vs 控制通路

**数据通路**。本层负责实例化和接线。各队列内部的命令与数据 FIFO、加宽转换、归约填充和输出握手见 [operand_queue.md](operand_queue.md)。

```
VRF ── operand_i[9] ──> 9 个 operand_queue ──> 各 VFU
                           ├─ AluA/AluB ────────> valu（2 操作数）
                           ├─ MulFPUA/B/C ──────> vmfpu（3 操作数）
                           ├─ StA ──────────────> VSTU
                           ├─ SlideAddrGenA ────> SLDU / addrgen
                           └─ MaskB/MaskM ──────> MASKU
```

**控制通路**：

- `operand_queue_cmd_i`（来自 operand_requester/lane_sequencer）驱动每个队列的"哪些元素属于哪条指令"。
- `operand_queue_ready_o` 反压给 operand_requester（队列满了就暂停取数）。
- `lsu_ex_flush` 只 flush 部分队列（见坑）。

## 4. 上下游依赖

- **上游**：`lane`（例化它）；数据来自 `vector_regfile`（经 operand_requester 路由），命令来自 `operand_requester`。
- **下游**：`vector_fus_stage`（valu/vmfpu）、VSTU、SLDU/addrgen、MASKU。
- **9 个 `operand_queue` 实例**（对应 `opqueue_e` 枚举）：

| 队列 | 目的 FU | CmdBufDepth | DataBufDepth | 特殊参数 |
|---|---|---|---|---|
| `AluA` | ALU 操作数 A | `ValuInsnQueueDepth`=4 | 5 | `SupportReduct` |
| `AluB` | ALU 操作数 B | 4 | 5 | `SupportReduct`、`SupportNtrVal` |
| `MulFPUA` | MFPU 操作数 A | `MfpuInsnQueueDepth`=4 | 5 | `SupportReduct` |
| `MulFPUB` | MFPU 操作数 B | 4 | 5 | `SupportReduct`、`SupportNtrVal` |
| `MulFPUC` | MFPU 操作数 C | 4 | 5 | `SupportReduct`、`SupportNtrVal` |
| `StA` | STU 存数操作数 | `VstuInsnQueueDepth + MaskuInsnQueueDepth`=5 | 2 | flush |
| `SlideAddrGenA` | SLDU/addrgen | `VlduInsnQueueDepth`=4 | 2 | `AccessCmdPop`、flush |
| `MaskB` | MASKU（vrgather 的 vs2） | `MaskuInsnQueueDepth + VrgatherOpQueueBufDepth` | 同左 | `AccessCmdPop` |
| `MaskM` | MASKU（v0 掩码） | `MaskuInsnQueueDepth`=1 | 1 | flush |

## 5. 改造点（P2 加新功能单元的接线处）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 SFU** | 在 `opqueue_e` 枚举加一个 `Sfu` 队列号，本模块**新增一个 `operand_queue` 实例**（单操作数，仿 `AluA`），输出 `sfu_operand_o` 给 SFU | SFU 逐元素单操作数，所以加 1 个队列即可；`NrOperandQueues` 从 9 改成 10 |
| **P2 VME 取操作数** | 若 VME 从 lane 的 VRF 取操作数，需**再加 VME 的操作数队列**（仿 `SlideAddrGenA`/`MaskB`，因为都是跨 lane 单元取数） | VME 跨 lane 取 A/B，参考 SLDU/MASKU 的队列接法 |

## 6. 坑 / 注意事项

- **`lsu_ex_flush` 只 flush 一部分队列**：`StA`、`SlideAddrGenA`、`MaskM` 接 `lsu_ex_flush_o`；`AluA/B`、`MulFPUA/B/C`、`MaskB` 接 `1'b0`（不 flush）。原因是 store 异常时只需清空"和访存相关"的队列，计算队列不用动。
- **队列深度差别很大**：ALU/MFPU 的 DataBufDepth=5（深，给计算流水缓冲），MaskM 只有 1（浅，掩码一条指令只有一个 v0），`MaskB` 深度 = `MaskuInsnQueueDepth + VrgatherOpQueueBufDepth`（深，vrgather 需要缓冲大量源元素）。这些深度反映了各 FU 的吞吐/延迟需求，不是随便设的。
- **`AccessCmdPop=1` 的两个队列**。`MaskB` 的命令弹出信号经 [lane 打拍](../../ara/hardware/src/lane/lane.sv#L224) 后送到 lane_sequencer，更新 vrgather 命令计数。`SlideAddrGenA` 的命令弹出信号用于推进 [lane 内的共享通道仲裁队列](../../ara/hardware/src/lane/lane.sv#L644)。其他实例不向外报告命令弹出。
- **`StA` 的 CmdBufDepth = Vstu + Masku**：store 队列和掩码共享深度，因为 store 的掩码处理涉及 MASKU。
- **末尾断言**：`VrgatherOpQueueBufDepth` 必须是 2 的幂（`% 2 != 0` 就 `$fatal`）。
- **`SupportNtrVal` / `SupportIntExt2/4/8` / `SupportReduct`** 分别控制末字填充、整数加宽和归约初值处理。加宽输出的进度控制也依赖相应参数，详见 [operand_queue.md](operand_queue.md)。
