# lane

- **文件路径**：`hardware/src/lane/lane.sv`（720 行）
- **依赖层**：Level 4（`Bender.yml`，lane 是 ara 里被 `gen_lanes` 例化 NrLanes 份的单元）
- **官方文档**：`docs/source/modules/lane/lane.md`

## 1. 职责（一句话）

Ara 的**单个向量 lane**：含 VRF 切片 + 功能单元（ALU/MFPU）+ 操作数投递（operand_requester/queues）+ lane 级调度（lane_sequencer）。NrLanes 个 lane 并行，每个处理向量元素的一个子集，数据通路 64-bit 宽。

## 2. 端口 / 配置参数

**关键参数**：

| 参数 | 含义 |
|---|---|
| `NrLanes` / `VLEN` | lane 总数 / 向量总位宽 |
| `FPUSupport` / `FPExtSupport` / `FixPtSupport` | 各精度/扩展开关 |
| `MaxVLenPerLane = VLEN/NrLanes` | 每 lane 的 VRF 切片位宽 |
| `VRFSizePerLane = MaxVLenPerLane*32` | 每 lane VRF 总大小（32 个寄存器×切片） |
| `DataWidth = $bits(elen_t) = 64` | **lane 数据通路固定 64-bit** |

**关键端口**（按对端分组）：

- 对 **sequencer**：`pe_req_i`/`pe_resp_o`/`pe_req_ready_o`、`global_hazard_table_i`（操作数依赖判断）、`alu_vinsn_done_o`/`mfpu_vinsn_done_o`
- 对 **dispatcher**：`vxsat_flag_o`/`fflags_ex_o`（定点/FP 异常标志）、`alu_vxrm_i`（舍入模式）
- 对 **VSTU**：`stu_operand_o`（存数操作数）
- 对 **SLDU/addrgen**：`sldu_addrgen_operand_o`、`sldu_mux_sel_i`、`sldu_red_valid_i`（归约）
- 对 **VLDU**：`ldu_result_*`（载入写回 VRF）
- 对 **MASKU**：`mask_operand_o`（掩码操作数）、`mask_i`/`mask_valid_i`（掩码 strobe）、`masku_vrgat_req_*`（vrgather 请求）
- 其它：`lane_id_i`（本 lane 编号）、`lsu_ex_flush_i/o`（store 异常 flush）、`scan_*`（DFT）

## 3. 数据通路 vs 控制通路

**控制通路**（指令怎么在 lane 内流动）：

```
pe_req_i ──> lane_sequencer（lane 级调度、hazard、生成 vfu_operation）
              └─> operand_requester（把 vfu_operation 转成 VRF 读请求）
                    └─> vector_regfile（VRF 切片，多 bank）
                    └─> operand_queues_stage（按功能单元缓冲操作数）
                          └─> vector_fus_stage（valu + vmfpu 计算）
                                └─> 结果写回 VRF
```

**数据通路**（lane 与全局单元交换数据，三进一出）：

```
lane ── stu_operand ──> VSTU（存）
     ── sldu_addrgen_operand ──> SLDU / addrgen
     ── mask_operand ──> MASKU（掩码/vrgather）
lane <── ldu_result / sldu_result / masku_result ── 写回 VRF
```

- 数据通路宽度 = **64-bit**（`DataWidth = $bits(elen_t)`），每周期每 lane 搬 64-bit。
- **Slide/AddrGen 仲裁**：SLDU、addrgen、ALU（归约）、FPU（归约）共享一条数据总线，lane 用 `fifo_v3` + `stream_mux` 仲裁谁先占用（`sldu_mux_sel_i` 选择）。

## 4. 上下游依赖

- **上游**：`ara`（`gen_lanes` 循环例化 NrLanes 份，传 `lane_id_i`）。
- **下游**（5 个子模块，见 Bender Level）：
  - `lane_sequencer`（L1）—— lane 级调度
  - `operand_requester`（L1）—— 从 VRF 读操作数
  - `vector_regfile`（L1）—— VRF 切片（多 bank）
  - `operand_queues_stage`（L2）—— 含 `operand_queue`（L1）
  - `vector_fus_stage`（L3）—— 含 `valu`（L2，内含 `simd_alu`/`simd_mul`/`simd_div`）+ `vmfpu`（L2）+ `fixed_p_rounding`（L2）

## 5. 改造点（最重要，P2 的 lane 内战场）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 SFU** | 在 `vector_fus_stage` 旁加 SFU 功能单元（仿 `valu`/`vmfpu`），操作数从 `operand_queues_stage` 接，结果写回 VRF | SFU 逐元素、无跨 lane 依赖 → **lane 内单元**，代价最小 |
| **P2 VME 取操作数** | 给 lane 加一条 **VME 操作数通道**（仿 `stu_operand`/`mask_operand`）：`operand_requester` 读 VRF → 新 operand queue → 输出 `vme_operand_o` 给 VME 单元 | VME 是全局单元（在 `ara.sv` 例化），但操作数 A/B 来自各 lane 的 VRF 切片 → lane 要提供跨 lane 取数通道 |
| **P2 累加器** | **不改 lane**：VME 累加器在专用 tile（不在 VRF），所以 lane 的 VRF/写回逻辑不涉及累加器 | 只有操作数读取走 lane，累加器独立 |
| **P1 SPM/DMA** | 不直接改 lane；访存走 VLSU，不经过 lane 本体 | — |

## 6. 坑 / 注意事项

- **VRF 按 SLEN=64bit 条带化**：每个 lane 只存 VRF 的 1/NrLanes 切片（`MaxVLenPerLane`），元素在 lane 间交错分布。跨 lane 取数（VME/SLDU/MASKU）必须重排。
- **lane 数据通路固定 64-bit**：`DataWidth = $bits(elen_t)`，这是 striping 的最小粒度，也是 VME 从 lane 取操作数的位宽基准。
- **`alu_vinsn_done`/`mfpu_vinsn_done` 只有 lane 0 的算数**：sequencer 里 `alu_vinsn_done_i = alu_vinsn_done[0]`（`ara.sv:299`），因为 ALU/MFPU 的指令计数器以 lane 0 为准——lane 0 必须是最后完成的那个，否则计数不准（sequencer 里的 `stall_lanes_desynch` 就是防这个）。
- **Slide/AddrGen 共享总线要仲裁**：SLDU/addrgen/ALU(归约)/FPU(归约) 抢一条数据总线，`sldu_mux_sel_i` + `fifo_v3` 维护顺序。加 VME 操作数通道时要想清 VME 是否也抢这条总线，还是另开一路。
- **VRF 是多 bank**：读请求广播、写请求带 byte-enable（`be_i`）。VME 取操作数要考虑 bank 冲突。
- **`pe_req_t_bits`/`pe_resp_t_bits` 是"为讨好 Verilator"的参数**：把 struct 当 bit 向量传，避免 Verilator 的 struct 参数问题，读代码看到这俩参数别困惑。
