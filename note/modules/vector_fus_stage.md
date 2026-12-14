# vector_fus_stage

- **文件路径**：`hardware/src/lane/vector_fus_stage.sv`（210 行）
- **依赖层**：Level 3（`Bender.yml`，lane 内的执行级）
- **官方文档**：`docs/source/modules/lane/vector_fus_stage.md`

## 1. 职责（一句话）

Ara 每个 lane 的**向量执行级**：例化并连接两个功能单元 **VALU（整数/定点 ALU）** 和 **VMFPU（乘法器/FPU）**，把操作数队列送来的数据算完，结果写回 VRF。是"计算发生的地方"，也是 **P2 加 SFU 的直接挂载点**。

## 2. 端口 / 配置参数

**关键参数**：

| 参数 | 含义 |
|---|---|
| `NrLanes` / `VLEN` | lane 数 / 向量位宽 |
| `FPUSupport` / `FPExtSupport` / `FixPtSupport` | 精度/扩展开关（传给 vmfpu） |
| `vaddr_t` | VRF 元素地址类型 |
| `vfu_operation_t` | 功能单元操作类型（来自 lane_sequencer） |

**关键端口**（按对端分组）：

- 对 **sequencer**：`vfu_operation_i`/`vfu_operation_valid_i`（指令派发）、`alu_ready_o`/`mfpu_ready_o`（反压）、`alu_vinsn_done_o`/`mfpu_vinsn_done_o`（完成）
- 对 **operand queues**：`alu_operand_i[1:0]`（2 个）、`mfpu_operand_i[2:0]`（**3 个**，FMA 用）
- 对 **VRF**：`alu_result_*`/`mfpu_result_*`（req/id/addr/wdata/be/gnt，结果写回）
- 对 **dispatcher**：`alu_vxrm_i`（舍入模式）、`vxsat_flag_o`（定点饱和）
- 对 **CVA6**：`fflags_ex_o`/`fflags_ex_valid_o`（FP 异常标志，只来自 vmfpu）
- 对 **SLDU（归约）**：`sldu_operand_i`、`sldu_alu_*`/`sldu_mfpu_*`（归约握手）、`alu_red_complete_o`/`fpu_red_complete_o`
- 对 **MASKU**：`mask_operand_o[1:0]`（比较结果送 MASKU 构造掩码）、`mask_i`/`mask_valid_i`（掩码 strobe）

## 3. 数据通路 vs 控制通路

**数据通路**（算数主路径）：

```
operand queues ── alu_operand_i[1:0] ──> i_valu ── alu_result_* ──> VRF 写回
operand queues ── mfpu_operand_i[2:0] ─> i_vmfpu ── mfpu_result_* ─> VRF 写回
```

**控制通路**（指令怎么进来、状态怎么出去）：

```
lane_sequencer ── vfu_operation_i ──> i_valu / i_vmfpu（执行）
i_valu ── alu_vinsn_done_o ──> sequencer（完成计数）
i_vmfpu ── mfpu_vinsn_done_o ─> sequencer
i_vmfpu ── fflags_ex_o ──> CVA6（FP 异常）
i_valu + i_vmfpu ──> vxsat_flag_o（饱和标志合成）
```

- 本模块**只有两处组合逻辑**（`always_comb` 之外）：`mask_ready_o = alu_mask_ready | mfpu_mask_ready`（掩码就绪合成）和 `vxsat_flag_o = alu_vxsat | mfpu_vxsat`（饱和标志合成），其余全是例化。

## 4. 上下游依赖

- **上游**：`lane`（例化它，传操作数、`vfu_operation`、掩码）。
- **下游**：`valu`（`i_valu`，内含 `simd_alu`/`simd_mul`/`simd_div`）、`vmfpu`（`i_vmfpu`）。
- **关键 struct**：`vfu_operation_t`（来自 `ara_pkg.sv`，描述一条要执行的操作）。

## 5. 改造点（最重要，P2 的 SFU 挂载点）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 SFU** | 在本模块**新增一个 `i_sfu` 例化**（仿 `i_valu`/`i_vmfpu`）：接自己的操作数、结果写回 VRF、掩码、必要时归约握手；`vxsat_flag_o`/`mask_ready_o` 的合成表达式要加 SFU 的项 | SFU 是**逐元素、无跨 lane 依赖**的 lane 内单元，这里就是它的正确位置；照抄 valu/vmfpu 的接线即可 |
| **P2 VME** | **不在这里改**：VME 是全局单元（在 `ara.sv` 例化），不在 lane 内；但本模块是"功能单元怎么接操作数/写回/掩码"的**参照模板** | VME 的 all-to-all 取操作数参照 SLDU/MASKU，不是本模块 |

## 6. 坑 / 注意事项

- **掩码是 ALU 和 MFPU 共享的**：单个 `mask_i`/`mask_valid_i` 同时广播给两个单元，`mask_ready_o = alu_mask_ready | mfpu_mask_ready`。源码注释（91-94 行）明确警告：**如果 MASKU 的指令队列深度 > 1，并发的 masked MUL + ADD 会把 mask 错误广播给两个单元**——需要给 mask 加 tag 才能解决。目前 `MaskuInsnQueueDepth=1` 所以没事，但改 MASKU 队列深度时要小心这里。
- **`vxsat_flag_o = alu_vxsat | mfpu_vxsat`**：定点饱和标志是两个单元"或"出来的，任何一个单元饱和就置位。加 SFU 时若 SFU 也有饱和/标志，要并进这个表达式。
- **`fflags_ex` 只来自 vmfpu**：整数 ALU 不产生 FP 异常，所以 `fflags_ex_o` 直接从 `i_vmfpu` 引出。
- **操作数数量不同**：ALU 2 个操作数，MFPU **3 个**（`mfpu_operand_i[2:0]`，供 FMA 的 A/B/C）。加 SFU 时要想清 SFU 要几个操作数（exp/tanh/erf 都是单操作数）。
- **归约握手是"请求/有效/就绪/授予"四件套**：`sldu_alu_req_valid_o`（请求）→ `sldu_alu_valid_i`（SLDU 回应有效）→ `sldu_alu_ready_o`/`sldu_alu_gnt_i`（就绪/授予）。SFU 若参与归约要照这套接。
