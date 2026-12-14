# operand_queue

- **文件路径**　[hardware/src/lane/operand_queue.sv](../../ara/hardware/src/lane/operand_queue.sv)（557 行）
- **依赖层**　[Level 1](../../ara/Bender.yml#L35)，由 Level 2 的 [operand_queues_stage](operand_queues_stage.md) 在每个 lane 内例化 9 次。
- **官方文档**　[docs/source/modules/lane/operand_queue.md](../../ara/docs/source/modules/lane/operand_queue.md)

## 1. 职责（一句话）

每个 `operand_queue` 服务一条操作数通道，把 VRF 返回的 64 位字按命令缓存、选取和转换，在下游接收后推进，直到这条命令要求的元素全部交付。

读这个模块时，先分清三个事件。**下游接收一次输出、队列用完一个 VRF 字、队列完成一条命令**，三者可以发生在不同拍。第 3.4 节用 `vwadd.vv` 把它们串起来。

## 2. 端口 / 配置参数

### 2.1 参数

参数定义见 [operand_queue.sv 第 11–31 行](../../ara/hardware/src/lane/operand_queue.sv#L11)。实际取值由 [operand_queues_stage.sv](../../ara/hardware/src/lane/operand_queues_stage.sv#L67) 决定。

| 参数 | 作用 |
|---|---|
| `CmdBufDepth` / `DataBufDepth` | 分别以命令条数、64 位字数计深度。例如 `AluB` 为 4 / 5，`MaskM` 为 1 / 1。 |
| `DataWidth` / `StrbWidth` | 由 `elen_t` 推导为 64 bit / 8 B。加宽时输出仍是 64 bit，每次能送出的元素数减少。 |
| `NrLanes` / `VLEN` | 确定 lane 编号和元素计数的位宽。每个实例只处理本 lane 的数据。 |
| `SupportIntExt2/4/8` | 分别使能 2、4、8 倍整数扩展及对应的分次输出控制。`AluA/B` 三项全开，`MulFPUA/B/C` 只开 2 倍。 |
| `FPUSupport` | 控制浮点格式和转换硬件的生成。 |
| `SupportReduct` / `SupportNtrVal` | 前者控制归约初值的选取，后者控制末字中无效位置的填充。 |
| `NrSlaves` / `AccessCmdPop` | 前者决定下游 ready 向量宽度，当前实例均为 1。后者决定是否向外报告命令弹出。 |

### 2.2 关键端口

| 信号 | 方向 | 发生了什么 |
|---|---|---|
| `operand_queue_cmd_i`、`operand_queue_cmd_valid_i` | 输入 | requester 送来一条命令，valid 有效即压入命令 FIFO。 |
| `operand_issued_i` | 输入 | 该队列的 VRF 读请求获得 bank 授权，先预留一个数据槽。 |
| `operand_i`、`operand_valid_i` | 输入 | VRF 的 64 位读数据实际返回，压入数据 FIFO。 |
| `operand_queue_ready_o` | 输出 | 告知 requester 还能否为本队列发起新的 VRF 读。 |
| `operand_o`、`operand_valid_o`、`operand_ready_i` | 输出、输出、输入 | 向下游交付处理后的 64 位字。有效且下游就绪才算接收。 |
| `operand_target_fu_o`、`cmd_pop_o` | 输出 | 分别提供队首命令的目标单元和可选的命令弹出脉冲。 |
| `lane_id_i`、`flush_i` | 输入 | 归约时区分 lane 0 和其他 lane，异常时清空本队列及进度。 |

## 3. 数据通路 vs 控制通路

### 3.1 两条 FIFO 如何配合

见 [第 55–112 行](../../ara/hardware/src/lane/operand_queue.sv#L55)。以 `AluB` 为例，命令来自 requester，实际数据由 VRF 输出交叉开关送达。

```text
operand_requester ──► i_cmd_buffer   ── cmd ──────────┐
                                                      ├─► type_conversion ─► operand_o
vector_regfile ─────► i_input_buffer ── ibuf_operand ─┘

operand_valid_o && |operand_ready_i ─► obuf_control
                                        ├─► select_d / elem_count_d
                                        ├─► ibuf_pop  ─► i_input_buffer
                                        └─► cmd_pop   ─► i_cmd_buffer
```

命令类型 [`operand_queue_cmd_t`](../../ara/hardware/src/lane/lane.sv#L147) 由 [requester 第 350–357 行](../../ara/hardware/src/lane/operand_requester.sv#L350) 组装。

- `eew` 和 `conv` 指定源元素宽度与转换方式。
- `elem_count` 是本次请求在**本 lane** 要交付的元素数，来自 `effective_vector_body_length`。它可能经过长度换算，不能直接代入全局 `vl`。
- `is_reduct`、`ntr_red`、`target_fu` 用于归约中性值选择和目标单元标识。上游复用 `cvt_resize` 的两位来传 `ntr_red`。

一条命令可以对应多个输入字，一个输入字也可以对应多次输出。两个 FIFO 靠顺序配对。命令里没有指令 ID 或 VRF 地址，相关依赖和取数顺序由上游处理。

### 3.2 为什么 VRF 的数据还没回来，队列就可能满了

见 [第 114–139 行](../../ara/hardware/src/lane/operand_queue.sv#L114)。`ibuf_usage_q` 统计的是**已获授权、尚未用完的输入字数**，包括正在从 VRF 返回的字。

```systemverilog
ibuf_usage_d = ibuf_usage_q;
if (operand_issued_i) ibuf_usage_d += 1;
if (ibuf_pop)         ibuf_usage_d -= 1;
if (flush_i)          ibuf_usage_d = '0;
operand_queue_ready_o = (ibuf_usage_q != DataBufDepth);
```

[requester](../../ara/hardware/src/lane/operand_requester.sv#L283) 把 bank 的读授权归约成 `operand_issued_o`。[VRF](../../ara/hardware/src/lane/vector_regfile.sv#L48) 把读有效位和目标队列号延迟一拍。若等到 `operand_valid_i` 才占槽，下一次读可能已经发出。

以深度为 2 的队列为例，FIFO 里有 1 个字，另 1 个字刚获读授权。下一拍 `ibuf_usage_q = 2`，requester 暂停发读。返回的数据仍可入队，已经为它留好了位置。若本拍刚好弹出一个字，由于 ready 看的是 `_q`，下一拍才重新放行。

### 3.3 输入字怎样变成输出字

见 [类型转换逻辑](../../ara/hardware/src/lane/operand_queue.sv#L227) 和 [转换枚举](../../ara/hardware/include/ara_pkg.sv#L209)。先令 `conv_operand = ibuf_operand`，再根据 `cmd.conv` 改写。设一个输入字有 `N = 64 / 源元素位宽` 个元素。

| `cmd.conv` | 数据处理 | 每次握手推进的元素数 | `select_q` 步长 |
|---|---|---:|---:|
| `OpQueueConversionNone` | 常规直通，末字可按配置填充 | N | 0，每次弹出输入字 |
| `OpQueueConversionSExt2` / `ZExt2` | 2 倍符号扩展 / 零扩展 | N/2 | 4 B |
| `OpQueueConversionSExt4` / `ZExt4` | 4 倍符号扩展 / 零扩展 | N/4 | 2 B |
| `OpQueueConversionSExt8` / `ZExt8` | 8 倍符号扩展 / 零扩展 | N/8 | 1 B |
| `OpQueueConversionWideFP2` | 浮点重编码，例如 FP16→FP32、FP32→FP64 | N/2 | 4 B |
| `OpQueueAdjustFPCvt` | 选取、重排和补零，按 FP 单元要求准备输入，数值转换留给后级 | N/2 | 4 B |
| `OpQueueReductionZExt` | 归约初值或空 lane 的中性值 | 1 | 0，靠命令结束弹出 |

浮点加宽时，前导零计数器 `lzc` 用于处理非规格化数。例如 FP16→FP32 调用 [`fp32_from_fp16()`](../../ara/hardware/include/ara_pkg.sv#L307)。[第 414 行](../../ara/hardware/src/lane/operand_queue.sv#L414) 明确标注该重编码路径不支持 alt-16、alt-8，因此不能直接当作 BF16 转换器。

### 3.4 跟着 `vwadd.vv v8, v3, v2` 走完队列

设 4 个 lane、`SEW = 16`、`LMUL = 1`、`vl = 20`、`vstart = 0`，无掩码。只看 lane 0 从 `v3` 取数的 `AluB`。下文是按 RTL 推导的握手示例。

1. [dispatcher](../../ara/hardware/src/ara_dispatcher.sv#L1772) 把 `VWADD` 映射为宽一档的 `VADD`，两个源都选 `OpQueueConversionSExt2`。
2. [lane_sequencer](../../ara/hardware/src/lane/lane_sequencer.sv#L401) 把 `vs2 = v3` 送给 `AluB`。lane 0 负责 5 个源元素，依次为 `E0、E4、E8、E12、E16`，其中 `Ei = v3[i]`。
3. 按 [VRF 的 EW16 布局](../../ara/hardware/include/ara_pkg.sv#L386)，第一个字从低位到高位存放 `[E0, E8, E4, E12]`。第二个字是 `[E16, E24, E20, E28]`，本次只有 `E16` 有效。

为什么第一次输出能取到 **E0 和 E4**？[第 229 行](../../ara/hardware/src/lane/operand_queue.sv#L229) 先执行 `select = deshuffle_index(select_q, 1, cmd.eew)`。这里的 1 表示只换算单个 lane 内的字节位置。对于 EW16，`select_q = 0、4` 分别映射成 `select = 0、2`。再按 [第 346–347 行](../../ara/hardware/src/lane/operand_queue.sv#L346) 从两个 32 位区域各取一个 16 位数做符号扩展。

| 输出尝试 | 当前输入字 | `select_q → select` | 输出的两个 32 位槽（低位在前） | 元素进度 | `ibuf_pop` | `cmd_pop` |
|---|---|---|---|---|---:|---:|
| 第一次接收 | 字 0 | 0 → 0 | E0，E4 | 0 → 2 | 0 | 0 |
| 下游暂停 | 字 0 | 4 → 2 | E8，E12，保持不变 | 2 → 2 | 0 | 0 |
| 第二次接收 | 字 0 | 4 → 2 | E8，E12 | 2 → 4 | 1 | 0 |
| 第三次接收 | 字 1 | 0 → 0 | E16，E20（无效） | 4 → 6，达标后清零 | 1 | 1 |

最后一次握手时，计数按两个槽推进，`6 >= 5` 使两个 FIFO 一起弹出，无需再发送字 1 的另一半。高槽虽然带着 E20 的扩展值，但 [VALU](../../ara/hardware/src/lane/valu.sv#L479) 会用剩余元素数限制写回字节使能。**本例共 1 条命令、2 次 VRF 读、3 次成功输出。**

### 3.5 输出握手和弹出条件

[第 484–555 行](../../ara/hardware/src/lane/operand_queue.sv#L484) 没有显式 FSM。两个 FIFO 的队首、3 位的 `select_q` 和 `elem_count_q` 共同记录进度。

- `operand_valid_o = !ibuf_empty`。只有 `operand_valid_o && |operand_ready_i` 时才推进。下游反压期间，若没有 flush，当前字、选取位置和元素进度都保持。
- **弹出数据字**。直通模式每次接收都弹出。分次输出模式在 `select_q != 0 && select_d == 0` 时弹出，因为 3 位字节指针已绕回起点。
- **结束命令**。若更新后的 `elem_count_d >= cmd.elem_count`，同时置位 `ibuf_pop` 和 `cmd_pop`，清零选择指针和元素计数。这个条件也处理末字只用一部分的情况。
- `flush_i` 清空两个 FIFO，并将占用计数、选择指针和元素计数清零。当前 stage 仅向 `StA`、`SlideAddrGenA`、`MaskM` 传递访存异常 flush。

### 3.6 归约为什么需要两种填充

- **初值只参与一次**。以 `vredsum.vs` 为例，归约初值来自 `vs1[0]`。[OpQueueReductionZExt](../../ara/hardware/src/lane/operand_queue.sv#L399) 使 lane 0 保留最低元素，其余位置以及其他 lane 的整个字填中性值。求和填 0，按位与填全 1，有符号最小值归约填最大正数。具体编码见 [dispatcher 第 1453–1493 行](../../ara/hardware/src/ara_dispatcher.sv#L1453)。
- **末字的无效位置不能影响结果**。在默认转换分支中，若 `SupportNtrVal` 开启且末字不完整，[第 457–475 行](../../ara/hardware/src/lane/operand_queue.sv#L457) 用 `shuffle_index(b, 1, cmd.eew)` 定位要替换的字节。例如 EW16 只剩 3 个有效元素时，若物理顺序为 `[E0, E8, E4, E12]`，有效元素为 E0、E4、E8，替换 E12。若只剩 2 个，则要替换 E8 和 E12。

## 4. 上下游依赖

| 对端 | 接口与分工 |
|---|---|
| [lane_sequencer](lane_sequencer.md) → [operand_requester](operand_requester.md) | 前者拆分本 lane 的操作数请求，后者处理依赖、VRF bank 仲裁，并向本模块发送命令和读授权。 |
| [vector_regfile.sv](../../ara/hardware/src/lane/vector_regfile.sv#L102) → [operand_queues_stage](operand_queues_stage.md) | VRF 用读请求携带的目标队列号把数据路由到相应实例。 |
| [vector_fus_stage](vector_fus_stage.md)、VSTU、MASKU、SLDU / addrgen | 分别消费 ALU、MFPU、存数、掩码和共享通道的操作数。 |
| `MaskB.cmd_pop_o` | 在 [lane.sv 第 224–225 行](../../ara/hardware/src/lane/lane.sv#L224) 打一拍，送回 [lane_sequencer](../../ara/hardware/src/lane/lane_sequencer.sv#L222) 更新 vrgather 命令计数。 |
| `SlideAddrGenA.cmd_pop_o` | 由 [lane.sv 第 644–652 行](../../ara/hardware/src/lane/lane.sv#L644) 的共享通道仲裁逻辑消费，结束当前 SLDU 或 addrgen 的通道占用。 |

## 5. 改造点

以下是按 [单 Tile NPU 设计规划](../../plan/单Tile_NPU设计规划.md) 推导的接入建议。现有 RTL 尚未包含 VME 和 SFU 队列。

| 目标 | 具体改动或复用位置 | 设计时要确认 |
|---|---|---|
| P1 去一致性、接 SPM / DMA | 维持本模块的 VRF 接口。若调整访存异常路径，对照 stage 的 `flush_i` 接线和 requester 的请求取消逻辑。 | 已授权但未返回的读与队列清空时序要匹配，避免旧数据配上新命令。 |
| P2 加 VME，读取 A/B | 从 `opqueue_e`、`lane_sequencer` 的请求生成和 stage 的实例化入手。若 VME 接收原始 INT8/FP16 数据，可用 `OpQueueConversionNone`，由 VME 按 VRF 布局取数或重排。 | Zvt 的 `TWIDEN` 决定累加宽度。若把 INT8 输入先做 `SExt4`，一个 64 位字要分 4 次送出，单通道每次只能送 2 个源元素。先按 MAC 吞吐需求评估。 |
| P2 加 VME，处理 C | 矩阵乘累加直接读写独立的矩阵 tile。搬运 C 时，`vtmv.t.v` 通过队列读取向量源，`vtmv.v.t` 走 VRF 写回仲裁。 | `MulFPUC` 读的是 VRF 操作数，无法承担矩阵 tile 的累加状态和依赖跟踪。 |
| P2 加 SFU | 若复用 MFPU 队列，在队列外选择消费者并控制 ready。若独立取数，可按单源通道增加实例。 | 普通逐元素同宽输入可直通。若 SFU 要求更宽的内部格式，再核对转换能力、每字输出次数和反压。 |

## 6. 坑 / 注意事项

1. **两路 ready 的含义不同**。`operand_queue_ready_o` 管 VRF 新读请求，`operand_ready_i` 管下游接收。前者拉低时，已经获授权的字仍可能返回。
2. **命令 FIFO 没有独立的反压口**。`full_o`、`empty_o` 均未接出，输出 valid 只看数据 FIFO。加新通道时，要核对命令深度、在途请求上限和命令与数据的顺序。
3. **转换能力和进度控制必须配套**。[第 503–527 行](../../ara/hardware/src/lane/operand_queue.sv#L503) 中 `WideFP2` 和 `AdjustFPCvt` 的计数及选择指针也受 `SupportIntExt2` 门控。新实例只打开浮点支持却关闭该参数，可能反复送出同一部分数据。
4. **`cmd_pop_o` 不代表整条向量指令完成**。`AccessCmdPop = 0` 时外部始终看到 0，内部仍按 `cmd_pop` 弹出命令。观察上面的 `AluB` 例子应抓内部信号。
5. **末字填充不等于掩码处理**。默认分支的填充条件没有显式检查 `cmd.is_reduct`，该位控制中性值生成，非归约时 `ntr` 默认为零。掩码与最终写回字节使能仍由相应执行单元处理。
