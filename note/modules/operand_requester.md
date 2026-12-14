# operand_requester

- **文件路径**：`hardware/src/lane/operand_requester.sv`（**649 行**）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：`docs/source/modules/lane/operand_requester.md`

## 1. 职责（一句话）

**lane 内真正"从 VRF 取操作数"的模块**：把 lane_sequencer 发来的 `operand_request`（9 通道请求）逐元素变成对 VRF 的 bank 读请求、送给 operand queue；同时仲裁 VFU（ALU/MFPU/MASKU/VLDU/SLDU）的**写回**结果写进 VRF；并做**元素级 hazard 检测（chaining）**。

**它不做的**：不生成操作数请求（那是 lane_sequencer），不算数（那是 VFU），不调度指令（那是 sequencer）。它就是"**取数 + 写回仲裁 + 元素级节流**"这一层。

## 2. 端口 / 配置参数

- **关键参数**：`NrLanes`、`VLEN`、`NrBanks`（VRF bank 数 = 8）、`vaddr_t`、`operand_request_cmd_t`、`operand_queue_cmd_t`。
- **关键输入**：`global_hazard_table_i`（主 sequencer 的依赖矩阵，做 chaining 用）、`operand_request_i`/`operand_request_valid_i`（lane_sequencer 的 9 通道请求）、`operand_queue_ready_i`（operand queue 是否可收）、各 VFU 的 `*_result_*_i`（写回结果）。
- **关键输出**：`vrf_req_o`/`vrf_addr_o`/`vrf_wen_o`/`vrf_wdata_o`/`vrf_be_o`/`vrf_tgt_opqueue_o`（对 VRF 的逐 bank 读写）、`operand_queue_cmd_o`/`operand_queue_cmd_valid_o`（发给 operand queue 的命令）、`operand_request_ready_o`（回 lane_sequencer）、各 VFU 的 `*_result_gnt_o`/`*_result_final_gnt_o`（写回授权）。

## 3. 数据通路 vs 控制通路

### 数据通路（这里真有数据流了，和 sequencer 不同）

```
VFR（8 bank）
  ▲ 读：lane_operand_req（9 个 requester 逐元素读）
  │ 写：VFU 写回（ALU/MFPU/MASKU/VLDU/SLDU 的 *_result_*）
  │
  ▼ 仲裁（每 bank 一个 arb_tree）
vrf_req/addr/wdata/be → VRF；同时 operand_queue_cmd → operand queue
```

### 控制通路（三个机制）

**(a) 每通道一个 requester FSM（213–489 行）**：9 个 operand queue 各有一个独立的 requester，两态 FSM：

```
IDLE ──(收到 operand_request_valid)──> REQUESTING（取数，逐元素发 bank 请求）
REQUESTING ──(len 取完)──> IDLE（可立即接受下一条）
```

**(b) 元素级 chaining 的 stall 机制（173–205 行）**——这是本模块最核心的部分：

```systemverilog
assign stall = |(requester_metadata_q.hazard &
               ~(vinsn_result_written_q &
                 (~{NrVInsn{is_widening}} | waw_hazard_counter)));
```

- `hazard`：这个操作数依赖哪些指令（来自 lane_sequencer，前面讲过的 `hazard_vs1/vs2/vm/vd`）。
- `vinsn_result_written_q`：**本拍哪些指令写了一个元素**（由 VFU 写回的 grant 信号归约得到，186–195 行）。
- 逻辑含义：**有依赖（hazard 位）且依赖指令本拍还没写出元素 → stall**。这就是"写一个、读一个"的 credit-based chaining——消费者每个元素都要等生产者先写出一个元素。
- `is_widening`/`waw_hazard_counter`：widen 指令"读一次、写两次"，所以 WAW 依赖要等两次写都完成（toggle 计数器，396–398 行）。

**(c) VRF 仲裁器（491–647 行）**：每个 bank 一个 `rr_arb_tree`，分两级：

| 优先级 | 参与方 |
|---|---|
| **高优先级** | ALU、MFPU、MASKU（写回） + `AluA`~`MulFPUC` 读队列 |
| **低优先级** | VLDU、SLDU（写回） + `MaskB`~`SlideAddrGenA` 读队列 |

顶层仲裁高优先级**屏蔽**低优先级（`ExtPrio`）。每个 bank 独立仲裁，输出 `vrf_req/addr/wdata/be/tgt_opqueue`。

## 4. 上下游依赖

- **上游**：`lane_sequencer`（`operand_request`）、主 sequencer（`global_hazard_table_i`）、各 VFU（`*_result_*_i` 写回）。
- **下游**：`vector_regfile`（`vrf_*_o` 读写）、`operand_queue`（`operand_queue_cmd_o`）。
- **关键 struct**：
  - `operand_request_cmd_t`（lane.sv 定义）：lane_sequencer 发来的取数请求（`id/vs/eew/vl/vstart/hazard/target_fu` 等）。
  - `operand_queue_cmd_t`（lane.sv 定义）：发给 operand queue 的命令（`eew/elem_count/conv/ntr_red/target_fu/is_reduct`）。
  - `requester_metadata_t`（239–258 行）：每个 requester 的取数状态（`id/addr/len/vew/hazard/is_widening/waw_hazard_counter`）。
  - `payload_t`（224–230 行）：仲裁器载荷（`addr/wen/wdata/be/opqueue`）。

## 5. 改造点（最重要，逐条写）

| 目标 | 具体动哪一行/哪个信号/哪个 case | 备注 |
|---|---|---|
| **P2 加 VME（A/B 矩阵操作数跨 lane 取数）** | VME 的 A/B 矩阵操作数来自 VRF，走本模块的"逐元素取数 + chaining"。跨 lane all-to-all 取数需要**新增一类 requester**（类比 MaskB 的 vrgather 逐元素请求）或在现有 requester 上加 VME 专用取数模式 | 本模块是"元素级 chaining"的家，VME 跨 lane 长延迟操作数要在这里做逐元素/逐块节流 |
| **P2 加 VME（C 累加器）** | **不改本模块**：累加器是独立 tile 寄存器（不在 VRF），**不经过 operand_requester**，走独立的累加器数据通路 | 关键：operand_requester 只取 VRF，累加器不在这里 |
| **P2 加 VME（写回）** | VME 结果的写回若落到 VRF（A/B 结果）或独立 tile（累加器）要分清；若写 VRF，需在仲裁器（491–647 行）加一个 VME 写回 master | 现有写回 master 只有 ALU/MFPU/MASKU/VLDU/SLDU 5 个（`NrGlobalMasters=5`） |
| **P2 加 SFU** | SFU 逐元素指令，操作数取数完全复用现有 requester（照抄 ALU/MFPU 的 AluA/AluB 通道），**基本不改本模块**；写回在仲裁器加一个 SFU 写回 master（或复用 MFPU） | SFU 最简单 |
| **P1 去一致性 / SPM / DMA** | 不改本模块 | 访存地址在 addrgen，写回路径不变 |

## 6. 坑 / 注意事项

- **`stall` 就是元素级 chaining 的核心**（274–275 行）：它是"写一个、读一个"的 credit 系统（官方 doc 也这么说）。读懂这句就理解了 Ara 的元素级依赖节流。注意 `vinsn_result_written_q` 是"**本拍**有没有写"，不是累计——所以依赖每解一个元素，只放行一个元素的读。
- **final_gnt 延后一拍**（159–171 行）：VLDU/SLDU/MASKU 的写回 grant 要打一拍（`*_result_final_gnt_o`），保证"真正写进 VRF"才释放依赖，否则依赖会**提前释放**（注释 159–160 行明说）。
- **`vinsn_result_written` 的来源是写回 grant，不是完成信号**（186–195 行）：`alu_result_gnt_o` 等 grant 一握手，就算"写了一个元素"。这决定了 chaining 的粒度是"逐元素写回"。
- **widen 指令的 WAW 特例**（`is_widening` + `waw_hazard_counter`）：widen 读一个元素会写两个（结果翻倍宽），所以 WAW 依赖要等"两次写"都完成，用 toggle 计数器（396–398 行）数写回次数。读这行别漏掉 `~is_widening | waw_hazard_counter` 的括号优先级。
- **`scale_vl` 重新计算长度**（316–332 行）：store/slide 的 vl 指目标 EEW，源寄存器是旧 EEW，所以要用 `vtype.vsew`/`eew` 重新换算要取多少个元素（`scaled_vector_len_elements`）。这是"源 EEW ≠ vl EEW"的补偿。
- **vstart 在 lane_sequencer 已被改写**（335–339 行注释）：本模块用的 `vstart` 不是架构 vstart，而是 lane_sequencer 算好的"本 lane 本地起点"（`vstart/NrLanes`），slide 的 vstart 还被特殊处理成 0。
- **`NrMasters = NrOperandQueues + 5`**（221–222 行）：9 个读 requester + 5 个写回 master（ALU/MFPU/MASKU/VLDU/SLDU）。读 master `wen=0`，写回 master `wen=1`。
- **高优先级屏蔽低优先级**（627–646 行 `ExtPrio`）：ALU/MFPU/MASKU 的写回优先于 VLDU/SLDU/store 的读，防止计算单元的写回被访存饿死。
- **异常 flush 只清 StA/SlideAddrGenA/MaskM**（467–477 行）：store 异常时，只 flush 这三个访存相关的 requester，其它照常。
