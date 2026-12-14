# valu

- **文件路径**：`hardware/src/lane/valu.sv`（877 行）
- **依赖层**：Level 2（`Bender.yml`，含 Level 1 的 `simd_alu`/`simd_mul`/`simd_div`）
- **官方文档**：`docs/source/modules/lane/valu.md`（标题注明 **unpipelined**）

## 1. 职责（一句话）

Ara 的**向量 ALU**，以 SIMD 方式执行**整数 + 定点**运算，始终在 64-bit 数据通路上工作（`DataWidth = $bits(elen_t) = 64`）。浮点运算不在它这，在 `vmfpu`。是 `vector_fus_stage` 里 `i_valu` 的本体。

## 2. 端口 / 配置参数

**关键参数**：`NrLanes` / `VLEN` / `FixPtSupport`（定点开关）/ `vaddr_t` / `vfu_operation_t`。

**关键端口**：

- 对 **sequencer**：`vfu_operation_i`/`valid_i`（指令下发）、`alu_ready_o`（反压）、`alu_vinsn_done_o`（完成，注意是 `[NrVInsn-1:0]` 位向量）
- 对 **operand queues**：`alu_operand_i[1:0]`（A/B 两个操作数）+ `valid_i`/`ready_o`
- 对 **VRF**：`alu_result_req_o/id_o/addr_o/wdata_o/be_o/gnt_i`（结果写回）
- 对 **dispatcher**：`vxsat_flag_o`（定点饱和）、`alu_vxrm_i`（舍入模式）
- 对 **SLDU（归约）**：`alu_red_valid_o`/`alu_red_ready_i`、`sldu_operand_i`/`sldu_alu_valid_i`/`sldu_alu_ready_o`、`alu_red_complete_o`
- 对 **MASKU**：`mask_operand_o`（比较结果送出去构造掩码）、`mask_i`/`mask_valid_i`/`mask_ready_o`
- 其它：`lane_id_i`

## 3. 数据通路 vs 控制通路

**数据通路**（算数主路径）：

```
alu_operand_i[1:0] ──> simd_alu（核心 SIMD 计算单元，第 382 行）──> 结果队列(FIFO) ── alu_result_* ──> VRF 写回
                        （+ fixed_p_rounding 定点舍入）
```

**控制通路**（两条并行机制）：

1. **向量指令队列**（`vinsn_queue`，深度 `ValuInsnQueueDepth=4`）：一条指令经历三阶段，用三个指针跟踪——
   - `accept_pnt`（接收中）→ `issue_pnt`（发射中）→ `commit_pnt`（提交/写回中）
   - `issue_cnt`/`commit_cnt` 计数防溢出；队列满 `commit_cnt == VInsnQueueDepth` 时反压 `alu_ready_o`。

2. **归约状态机**（`alu_state_q`，6 状态，valu 最复杂的部分）：
   ```
   NO_REDUCTION ──(归约指令)──> INTRA_LANE_REDUCTION（lane 内顺序累加）
                                    └─> INTER_LANES_REDUCTION_TX（把本 lane 部分和发给 SLDU）
                                          └─> INTER_LANES_REDUCTION_RX（从 SLDU 收别 lane 部分和）
                                                └─> SIMD_REDUCTION（lane 0 做最终 SIMD 归约）
                                                └─> LN0_REDUCTION_COMMIT（lane 0 提交）
   ```

**关键行为**：
- **标量复制**：标量操作数按 `vsew` 复制填满 64-bit（EW8 复制 8 次、EW16 复制 4 次…）。
- **窄化**（`VNSRA`/`VNCLIP` 等）：每拍只产一半宽度，用 `narrowing_select_q` 交替写高/低半。
- **定点舍入/饱和**：`fixed_p_rounding` + `alu_vxsat_q`，`vxsat_flag_o` 在 commit 时更新。

## 4. 上下游依赖

- **上游**：`vector_fus_stage`（例化它，传 `vfu_operation`、操作数、掩码）。
- **下游**：`simd_alu`（SIMD 计算核心）、`fixed_p_rounding`（定点舍入）。
- **关键 struct**：`vfu_operation_t`（一条待执行操作）。

## 5. 改造点

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 SFU** | **不改 valu**：SFU 是独立功能单元（`vector_fus_stage` 里加 `i_sfu`，不是加进 valu） | valu 是 SFU 的**模板**：指令队列三阶段 + 结果队列 + 写回握手，SFU 照这套做 |
| **P2 VME** | 不相关（VME 是全局单元，且做浮点/整数矩阵乘，不经过 valu） | — |
| **P2 整数矩阵** | 若 VME 需要整数矩阵乘辅助，参考 valu 的归约状态机（跨 lane 收发部分和） | 但主计算在 VME 专用 tile 单元，不在 valu |

## 6. 坑 / 注意事项

- **归约状态机是 valu 最复杂的部分**（6 状态）：lane 内归约 + 跨 lane 归约（经 SLDU 收发部分和）+ lane 0 最终 SIMD 归约。读懂了它，就懂了 Ara 的归约是怎么"每个 lane 算一部分、再跨 lane 合并"的。
- **lane 0 和其它 lane 逻辑不同**，但为了层次化综合（hierarchical synth/pnr）需要"所有 lane 一模一样"，所以用 `lane_id` 运行时区分，而不是参数化——源码注释明确写了这一点（"A parameter would be perfect to save HW, but ... all lanes are the same"）。
- **unpipelined**：官方 doc 标题直接写了 ALU 是**非流水**的（单拍组合逻辑计算）。这也是为什么 DataBufDepth 要给 5 的缓冲（操作数队列深）。
- **结果队列是 FIFO**：写回 VRF 靠 `alu_result_gnt_i` 门控（VRF 写口被占时结果排队）。
- **窄化指令每拍只产一半**：`VNSRA`/`VNCLIP` 等要两拍才写满一个 word，`narrowing_select_q` 切换高/低半。
- **`alu_vinsn_done_o` 是 `[NrVInsn-1:0]` 位向量**（不是 1 位），每位对应一条 in-flight 指令，sequencer 用 lane 0 的这个信号做完成计数。
