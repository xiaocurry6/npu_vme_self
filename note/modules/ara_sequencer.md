# ara_sequencer

- **文件路径**：`hardware/src/ara_sequencer.sv`（**708 行**）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：`docs/source/modules/ara_sequencer.md`

## 1. 职责（一句话）

Ara 的**中央调度器 + 指令级（宏）依赖记分板**：从 dispatcher 收 `ara_req`，做 RAW/WAR/WAW 依赖检查、分配指令 ID、按每个 VFU 的指令队列深度做结构冲突仲裁，生成 `pe_req` 广播给所有 PE（各 lane + VLDU/VSTU/SLDU/MASKU），收拢 PE 完成信号，最后向 dispatcher 回 `ara_resp`（访存异常 / 标量结果）。

**它只做"指令级"宏依赖，不做元素级依赖**——元素级 chaining（同一寄存器不同元素之间的流水）在 lane 里的 `operand_requester` 做。sequencer 只负责"哪条指令依赖哪条指令"，把 hazard 位向量塞进 `pe_req`，让 lane 自己去 throttle 取操作数。

## 2. 端口 / 配置参数

- **关键参数**：`NrLanes`、`VLEN`、`ara_req_t`、`ara_resp_t`、`pe_req_t`、`pe_resp_t`、`exception_t`。
- **依赖参数（不可改）**：`NrPEs = NrLanes + 4`（4 个全局 PE = Load/Store/Slide/Mask）。

**关键端口**：

- 对 **dispatcher**：`ara_req_i`/`ara_req_valid_i`/`ara_req_ready_o`（收指令）、`ara_resp_o`/`ara_resp_valid_o`（回结果/异常）、`ara_idle_o`（无指令在途）。
- 对 **PE**：`pe_req_o`/`pe_req_valid_o`（广播指令）、`pe_vinsn_running_o`（哪些指令还在跑，供 lane 做 chaining 判断）、`pe_req_ready_i[NrPEs]`、`pe_resp_i[NrPEs]`（收完成）。
- 对 **FU 完成**：`alu_vinsn_done_i`、`mfpu_vinsn_done_i`（ALU/MFPU 完成信号与其它 PE 的 `pe_resp` 来源不同）。
- 对 **operand_requester**：`global_hazard_table_o`（[NrVInsn][NrVInsn] 依赖矩阵）。
- 标量结果：`pe_scalar_resp_i`/`pe_scalar_resp_valid_i`/`pe_scalar_resp_ready_o`（vmv.x.s / vcpop / vfirst 用）。
- 对 **addrgen**：`addrgen_ack_i`、`addrgen_exception_i`、`addrgen_exception_vstart_i`、`addrgen_fof_exception_i`。

## 3. 数据通路 vs 控制通路

sequencer 基本是**纯控制模块**：数据（向量元素、访存数据）不经过它，它只产控制信号。

### 控制通路（核心）

**FSM 只有 2 个状态**（第 228 行 `enum { IDLE, WAIT }`）：

```
IDLE ──(收到新指令、无冲突、VFU 队列有空)──> 发射 pe_req
  │                                          │
  │                                          ├─ 普通算术：留在 IDLE（不阻塞 dispatcher）
  │                                          └─ load/store / 标量结果指令：进 WAIT
WAIT ──(addrgen_ack 或 pe_scalar_resp_valid)──> 回 dispatcher，返 IDLE
```

- **IDLE**（387–528 行）：
  1. 若上一条 `pe_req` 已发但 operand requester 未就绪 → 保持输出、拉低 `ara_req_ready_o` 反压 dispatcher。
  2. 否则收新指令 → 检查 `&vinsn_queue_issue && !stall_lanes_desynch && !vinsn_running_full`（VFU 队列有空 + lane 未失同步 + 记分板未满）。
  3. 算 hazard（RAW/WAR/WAW）→ 组装 `pe_req_d` → 更新 global hazard table → 置 running 位 → 记 read/write list → 发射。
- **WAIT**（531–573 行）：保持 `pe_req` 输出，等 addrgen 的 ack（访存）或 scalar 结果，收到后 `ara_resp_valid_o=1` 回 dispatcher，返 IDLE。

### 关键数据结构

1. **记分板 `read_list_q`/`write_list_q`（第 232–237 行）**：32 个 `vreg_access_t = {vid, valid}`，记录"最近一次读/写每个 vreg 的指令 id"。三类 hazard（411–428 行）：**RAW = 写后读**（本指令读 vs1/vs2/vm，查 write_list 等之前的写者）；**WAR = 读后写**（本指令写 vd，查 read_list 等之前的读者）；**WAW = 写后写**（本指令写 vd，查 write_list 等之前的写者）。

2. **全局 hazard 表 `global_hazard_table`（第 121–143 行）**：[NrVInsn][NrVInsn] 矩阵，第 N 行 = 指令 N 依赖的所有指令位向量，转发给每个 lane 的 operand_requester 做元素级 chaining。

3. **指令槽位 `vinsn_running_q`（第 67 行）**：[NrVInsn=8] 位图 = 8 个在途指令槽位。发射时 LZC 找最低空闲槽占位（495–507 行），当该指令跑过的**所有 PE 都报 `vinsn_done`** 后槽位释放（383–384 行 `pe_vinsn_running_d &= ~vinsn_done`）。槽位一释放，它在 read/write_list 和 hazard 表里的记录**自动失效**（379–380、577 行）。槽位满 → `vinsn_running_full=1` → 反压 dispatcher。

## 4. 上下游依赖

- **上游**：`ara_dispatcher`（经 `ara_req`/`ara_resp`）。
- **下游**：`lane/lane_sequencer.sv`、`vlsu/vlsu.sv`（VLDU+VSTU）、`sldu/sldu.sv`、`masku/masku.sv`（都是 PE，接 `pe_req`/`pe_resp`）；`lane/operand_requester.sv`（接 `global_hazard_table`）。
- **关键 struct**：
  - `pe_req_t` / `pe_resp_t`：定义在 `hardware/include/ara/ara_typedef.svh`（不是 ara.sv！）。`pe_req_t` 里除了 dispatcher 传下来的所有 `ara_req` 字段，还多了 `id`、`vfu`、`start_lane`/`end_lane`、`hazard_vs1/vs2/vm/vd`。`pe_resp_t` 只有 `vinsn_done[NrVInsn-1:0]` 一个字段。
  - `ara_req_t` / `ara_resp_t`：定义在 `ara.sv`（85–174 行）。

## 5. 改造点（最重要，逐条写）

| 目标 | 具体动哪一行/哪个信号/哪个 case | 备注 |
|---|---|---|
| **P2 加 VME** | ① `vfu()`（240–251 行）和 `target_vfus()`（256–293 行）两个 function 里加新 VFU 类别（`VFU_Vme`），把矩阵指令的 `ara_op_e` 映射过去；② `ara_pkg.sv` 的 `ara_op_e`/`vfu_e` 枚举扩；③ VME 累加器是独立累加 Tile 寄存器（**不在 VRF**），VRF 记分板（`write_list`/`read_list`）覆盖不到它，需为累加器**单独建依赖跟踪** | VME 是**跨 lane 长延迟**，要确认它在 `vfu()` 里不落进 `default: VFU_None`，否则会被当成标量结果指令进 WAIT 等 scalar resp，行为全错 |
| **P2 加 VME（依赖链）** | VME 累加器依赖链（如 `vtmms` 连续累加同一 acc）若需要特殊 hazard 语义，在 411–428 行的 RAW/WAR/WAW 计算里加对应分支 | 现有记分板"每条指令只记一个 vid"可能不够表达"矩阵指令跨 lane 长延迟 + 部分完成"的粒度；且 VME 累加器是独立 Tile 寄存器（**不在 VRF**），VRF 记分板不覆盖它，需为累加器单独建依赖跟踪 |
| **P2 加 SFU** | 在 `vfu()`/`target_vfus()` 里把 SFU 逐元素 op 归到 `VFU_MFpu` 或 `VFU_Alu`（或新增 `VFU_Sfu`）；SFU 是逐元素指令，hazard 处理与普通算术完全一致，**基本不用改记分板** | SFU 比 VME 简单得多，走现有算术流水即可 |
| **P1 去一致性** | 不改 sequencer | 一致性补丁在 `ara_system.sv` 的 `axi_inval_filter`，不在 sequencer |
| **P1 接 SPM/DMA** | DMA 是**独立 AXI master**，不经 sequencer 发射；SPM 作为 VLSU 的访存目标，load/store 路径在 sequencer 里**保持不变**（addrgen 负责地址映射） | sequencer 只负责"访存指令要不要 WAIT、异常怎么回"，不关心访存落到 DRAM 还是 SPM |

## 6. 坑 / 注意事项

- **`vfu()` vs `target_vfus()` 不是一回事**：`vfu()` 返回"主 VFU"（一个），`target_vfus()` 返回位向量（多个）。一条指令可能命中多个 VFU——例如 masked 指令还额外跑 MASKU（第 507、658 行 `target_vfus_vec[VFU_MaskUnit] |= ~vm`），reduction 跑 ALU+SLDU。读发射逻辑（495–507 行）时要用 `vfu()`，读计数器（656–658 行）时要用 `target_vfus()`。
- **`pe_vinsn_running_o = vinsn_running_q`（第 101 行）**：它输出的是**聚合向量**（第 i 位 = 指令 i 是否在 Ara 任何地方跑），不是 per-PE 矩阵。per-PE 矩阵 `pe_vinsn_running_q` 只内部用。
- **`ara_req_ready_o` 默认 1，但三类指令发射后立刻拉 0 进 WAIT**（511–514 行）：load、store、以及 `!use_vd`（标量结果指令 vmv.x.s/vcpop/vfirst）。这正是 dispatcher 端"访存/标量结果要等后端完成才回 CVA6"的对端实现。
- **gold ticket / priority_pass（689–701 行）**：根因是**"先计数、后发射"**——指令在 accept 那拍就 `cnt_up`（684 行），但发射要等 `cnt < depth`。当队列刚好满时，新指令把 cnt 顶到 `depth+1` 自己被卡，随后 cnt 又落回 `depth`，此时 `cnt < depth` 仍为假 → 自锁。gold ticket 记录"我已计过数"（`gold_ticket_d` 在 `accepted_insn_stalled && cnt >= depth-1` 时置位），`priority_pass = gold_ticket_q && cnt == depth` 让它在计数器恰好等于上限时破例放行。读计数器逻辑时别漏了 `priority_pass`。
- **`stall_lanes_desynch`（110–118 行）**：ALU/MFPU 的完成计数以 **lane 0** 为参照，若 lane 0 先于其它 lane 完成，计数失真，必须整体 stall。这是"lane 失同步"保护。
- **start_lane/end_lane（149–221 行）**：语义是"首/末**不完整的行**里，真元素铺到了哪个 lane"，用来让 lane 外的全局 PE（VSTU/MASKU/SLDU）给空 lane 补 mock（占位）操作数、对齐成满 64-bit 包。消费点在 lane_sequencer 591 行 `if (lane_id_i > end_lane) vl += 1`。**EW64 是基准**（元素循环条带化 `element i → lane i%NrLanes`，所以 `start_lane = vstart%NrLanes`、`end_lane = vl%NrLanes - 1`）；例：`vse64, vl=6` → `end_lane=1`，lane 2/3 补 mock。EW8/16/32 因一个 64-bit 字打包多元素，多了 `&...`/`!(|...)` 的 guard 判断"是否落在部分行"。注释里的 `NrLanes << (64-vsew)` 是**笔误**，每 64-bit 字的元素数应为 `8 >> vsew`。改 VME 跨 lane 取数时要复用这套"哪个 lane 提供第几个元素"的约定。
- **`no_src_vrf()`（296–298 行）**：unmasked 的 `vle`/`vlse` 不需要 VRF 源操作数，发射时可以绕过"operand requester 是否就绪"的检查（390 行）。
- **token 去重（650 行）**：`accepted_insn = ara_req_valid_i & (ara_req_token_q != ara_req_i.token)`，用 dispatcher 每条指令翻转一次的 token 避免同一条指令被重复计数。
- **hazard 的 slide 特例（483–486 行）**：`VSLIDEUP`/`VSLIDEDOWN` 不能无条件 chaining，有额外 stall 条件；`vslide1up/down` 注释里标了 ToDo（可再优化 2 拍后 chain）。
- **记分板只记基址寄存器，不遍历 LMUL/EMUL 组**：`read_list`/`write_list` 和 hazard 计算只用 `vs1/vs2/vd` 一个 key，没有 `for (i<emul)` 遍历整组。这依赖不变量"**同 EMUL 的寄存器组对齐且不重叠，基址唯一标识整组**"。跨尺寸重叠由 dispatcher 兜底：跨 LMUL 进 `WAIT_IDLE`（dispatcher 689–694 行），跨 EMUL 靠 `eew_q`（group-aware）+ reshuffle。对比：dispatcher 的 `eew_q` 是 group-aware 的（3700–3734 行遍历 emul 组），sequencer 是粗粒度的。**P2 VME 累加器是独立 Tile 寄存器（不在 VRF），这条 VRF 记分板的"基址唯一标识"不变量对它完全不适用，需单独建一套累加器依赖跟踪。**
- **两套独立的资源限制，别混**：全局指令槽位 `vinsn_running_q`（NrVInsn=8，所有指令共享，发射占、全部 PE done 才释放）≠ 每 VFU 队列深度 `InsnQueueDepth`（ALU=4/MFPU=4/SLDU=2/MASKU=1…，accept 就计数、该 VFU done 减一）。发射要两套都不满：`!vinsn_running_full`（406 行）且 `&vinsn_queue_issue`（406 行）。
