# masku

- **文件路径**：`hardware/src/masku/masku.sv`（1688 行）
- **依赖层**：Level 2（`Bender.yml`，含 Level 1 的 `masku_operands`）
- **官方文档**：`docs/source/modules/masku/masku.md`

## 1. 职责（一句话）

Ara 的**掩码单元**，负责所有跟"掩码布局"相关的活：**生成/分发掩码谓词位、执行掩码类指令、执行 vrgather**。它是 Ara 的 **all-to-all 单元**（从任意 lane 取操作数、把结果广播回所有 lane），也是**唯一能做 bit 级重排的单元**。

## 2. 端口 / 配置参数

**关键参数**：`NrLanes` / `VLEN` / `vaddr_t` / `pe_req_t` / `pe_resp_t`；`DataWidth=64`、`strb_t`。

**关键端口**：

- 对 **sequencer**：`pe_req_i`/`valid_i`、`pe_req_ready_o`、`pe_resp_o`、`pe_vinsn_running_i`、`result_scalar_o`/`valid_o`（**标量结果**，vcpop/vfirst 返回给 sequencer→CVA6）
- 对 **lane（操作数输入）**：`masku_operand_i[NrLanes-1:0][NrMaskFUnits+2-1:0]`（每 lane 4 路：mask、vd、ALU 结果、FPU 结果）+ valid/ready
- 对 **lane（结果写回）**：`masku_result_req_o/id_o/addr_o/wdata_o/be_o` + gnt
- 对 **lane（vrgather）**：`masku_vrgat_req_valid_o`/`ready_i`/`req_o`（向 lane 的 MaskB 队列请求源元素）
- 对 **VFU（掩码分发）**：`mask_o[NrLanes-1:0]`（每 lane 一个字节 strobe）、`mask_valid_o`、`mask_valid_lane_o`、`lane_mask_ready_i`/`vldu_mask_ready_i`/`vstu_mask_ready_i`/`sldu_mask_ready_i`

## 3. 数据通路 vs 控制通路

**数据通路**（两条，都是 all-to-all）：

```
① 掩码分发：lane 的 v0 ── masku_operand_i ──> masku_operands（deshuffle）──> mask_o（每 lane 一个字节 strobe）──> 各 VFU（ALU/MFPU/VLSU/SLDU）
② vrgather：lane 索引 ──> masku ── masku_vrgat_req ──> 各 lane 的 MaskB 队列（取源元素）──> 收集 → 写回
```

**控制通路**（一条指令经历四阶段计数）：

```
read_cnt（读操作数）→ issue_cnt（发射）→ processing_cnt（结果队列校验）→ commit_cnt（提交写回）
```

- 内部有**两个指针**：`mask_pnt`（读掩码操作数的位指针）、`vrf_pnt`（写结果的位指针），配合四个计数器在"全 VRF word"上逐位推进。
- **三个子模块**：`masku_operands`（做所有 shuffle/deshuffle，第 117 行）、`fifo_v3`×2（掩码队列/结果队列）、`popcount`（vcpop 位计数）。
- **vrgather 逻辑**（第 492-527 行）：`VrgatherParallelism=1`（串行处理）、`vrgat_req_fifo`/`vrgat_idx_fifo` 两个 FIFO。

## 4. 上下游依赖

- **上游**：`ara`（例化它，接 `pe_req`、lane 操作数、VFU 掩码）。
- **下游**：`masku_operands`（shuffle/deshuffle）、`popcount`。
- **关键 struct**：`vrgat_req_t`（vrgather 请求）、`masku_fu_e`（目标 FU 标记）。

## 5. 改造点

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 tile↔VRF（`vtmv.v.t`/`vtmv.t.v`）** | **不在 masku 改**：这是 VME 单元的活，但 **masku 的 all-to-all 就是参照**——VME 单元照 masku/sldu 这套"从各 lane 取数 → 中心单元处理 → 广播回 lane"的模式接 | vtmv 是 VRF↔tile 搬移，仿 masku 的 deshuffle + 分发 |
| **P2 VME 取操作数（A/B）** | **不在 masku 改**：VME 从 lane 的 VRF 取矩阵操作数，参照 masku 的 `masku_operand_i` + `masku_operands` deshuffle 通路 | 矩阵操作数也是"跨 lane 取数 + 重排"，masku 是模板 |
| **P2 掩码矩阵指令（若需要）** | 若 VME 支持带掩码的矩阵指令，可复用 masku 的 **字节 strobe 分发机制**（`mask_o` → 各 FU） | 目前 Zvt 的 vtle/vtse 明确"不支持 mask"，矩阵算术也可能不支持，暂不需要 |

## 6. 坑 / 注意事项

- **唯一能做 bit 级重排的单元**：掩码位在 v0 里不是顺序存的（用 EW8/16/32/64 布局编码，刻意避开 EW1），所以只有 masku 能处理 bit-level reshuffle。VME 取操作数时也要想清"操作数的字节/位布局"由谁重排。
- **vrgather 是两阶段**：① 索引经 ALU 注入（复用 ALU→MASKU 的现成连接）；② 用 `vd` 操作数队列走 `MaskB` 转发源元素（因为 vrgather 的源请求非标准，不走主 sequencer）。`MaskB` 队列深度 = `MaskuInsnQueueDepth + VrgatherOpQueueBufDepth`（为 vrgather 加深）。
- **`VrgatherParallelism = 1`**：vrgather 是**串行**处理的（一个周期处理一个元素），这是性能瓶颈——大 vrgather 很慢。
- **`masku_operand_i` 是每 lane 4 路**（`NrMaskFUnits+2 = 4`）：mask、vd、ALU 结果、FPU 结果。这 4 路是"shuffled"格式（交错分布在 lane），`masku_operands` 负责 deshuffle。
- **掩码 strobe 是按字节的**：`mask_o` 的每一位对应数据总线的一个字节，1=写、0=不写。`mask_valid_lane_o` 和 `lane_mask_ready_i` 是 lane 侧的握手。
- **标量结果走独立通道**：`result_scalar_o`/`valid_o` 直接回 sequencer（vcpop/vfirst），不经 VRF 写回。
- **四阶段计数**（read/issue/processing/commit）是 masku 的执行节奏，每个阶段一个计数器，别和 valu 的三指针（accept/issue/commit）混淆——masku 多一个"processing"（结果队列校验）阶段。
