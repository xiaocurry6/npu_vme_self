# Ara 代码梳理笔记 —— 目录与总览

> 目的：P0 交付物之一，也是 P1/P2 改硬件的前提。这份笔记不是"代码誊抄"，而是一张**改造地图**：
> 每读一个模块，都要回答"我要在这里改什么（P1 去一致性/接 SPM+DMA、P2 加 VME、P2 加 SFU）"。
>
> 锁定基线：Ara `34bd3bc`（`dev/npu` 分支）、CVA6 `99eac9a`（PULP fork）。默认配置 `nr_lanes=4`、`VLEN=4096`。

## 目录结构

| 文件 | 内容 |
|---|---|
| `README.md`（本文件） | 读码方法论、阅读顺序、关键常量速查、模块清单 |
| `模块笔记模板.md` | 每个模块的统一笔记模板，复制即用 |
| `图01-AXI互联拓扑.md` | 单 Tile 的 AXI master/slave 拓扑（P1 改数据通路的主战场） |
| `图02-向量指令生命周期.md` | 一条向量指令从 CVA6 到 lane 再写回的完整路径（P2 加指令的模板） |

## 一、读码方法论（先读这四条再进 RTL）

1. **按依赖顺序读，别按文件名顺序读。** 仓库的 `Bender.yml` 已经把源码按 **Level 0 → Level 7** 标好了，这就是拓扑依赖顺序，也就是推荐阅读顺序（见下方"阅读顺序"）。
2. **官方文档先于代码。** `docs/source/modules/` 有逐模块 `.md`（`ara_dispatcher.md` / `ara_sequencer.md` / `ara_soc.md` / `ara_system.md` / `segment_sequencer.md` + `lane/` / `masku/` / `sldu/` / `vlsu/` 子目录）。`FUNCTIONALITIES.md` 列了已支持的指令。先读文档建立心智模型，再对照源码。
3. **文件分级读，不是每个文件都精读：**
   - **精读**（几百行的控制/集成骨架）：`ara_system.sv`(291)、`ara_soc.sv`(625)、`ara.sv`(684)、`ara_sequencer.sv`(708)、`axi_inval_filter.sv`(极短)。
   - **抓接口+状态机，别抠细节**：`ara_dispatcher.sv`(3803)、`lane/lane_sequencer.sv`、`lane/operand_requester.sv`、`vlsu/addrgen.sv`。读懂"输入什么/输出什么/状态机怎么转"，跳过参数宏展开。
   - **只懂接口即可**：`sldu/sldu_op_dp.sv`(**16816 行**，全是大 case 展开的 slide/reshuffle 数据通路)、`lane/vmfpu.sv`(2402)。看 module 头 + 一句话功能就够。
4. **用波形/trace 把静态阅读变活。** 已跑通的 `apps/vec_add_demo` + 仓库自带 `scripts/wave_*.tcl`，可抓 dispatcher→sequencer→lane→VLSU 的实际信号流。

## 二、关键常量速查（读码前先背熟，几乎每个模块都用到）

| 常量 | 值 | 含义 |
|---|---|---|
| `NrLanes` | 4（默认） | 向量 lane 数 |
| `VLEN` | 4096 bit | 单个向量寄存器位宽 |
| `NrVInsn` | 8 | 最多同时 in-flight 的向量指令数 |
| `NrVFUs` | 7 | VFU 种类数 |
| `NrPEs` | `NrLanes + 4` | 处理单元总数（见下） |

**VFU 枚举 `vfu_e`（`ara_pkg.sv:366`）**：
`VFU_Alu` / `VFU_MFpu` / `VFU_SlideUnit` / `VFU_MaskUnit` / `VFU_LoadUnit` / `VFU_StoreUnit` / `VFU_None`。

**PE 索引（`ara_pkg.sv:374` 的 `vfu_offset_e`）**：

| PE 索引 | 含义 |
|---|---|
| `[0 .. NrLanes-1]` | 各 lane（ALU/FPU 计算、VRF 切片） |
| `NrLanes + OffsetLoad`(0) | VLDU 向量装载单元 |
| `NrLanes + OffsetStore`(1) | VSTU 向量存储单元 |
| `NrLanes + OffsetMask`(2) | MASKU 掩码/vrgather 单元 |
| `NrLanes + OffsetSlide`(3) | SLDU 滑动/重排单元 |

> 所有 PE 统一接 `pe_req`/`pe_resp`/`pe_req_ready` 总线，由 sequencer 统一调度。**加 VME/SFU 时也要想清楚：VME 是"跨 lane 的第 5 个全局 PE"还是"每个 lane 内的功能单元"？** 这正是读码时要反复问的问题。

**向量寄存器文件 VRF**：32 个寄存器 × VLEN，以 **SLEN=64 bit 粒度按 lane 条带化（stripe）分布**（`ara_pkg.sv:378` 有图）。这决定了：跨 lane 取数必须走 shuffle/crossbar——**VME 外积要跨 lane 取数，这套 striping + 重排就是 all-to-all 互联设计的直接依据**。

**指令队列深度**（`ara_pkg.sv:105`）：VALU/MFPU/VLDU/VSTU=4，SLDU=2，MASKU=1。

## 三、阅读顺序（Bender.yml Level 0→7 + 官方文档对照）

| 层 | 文件 | 官方文档 | 读法 | 主要改造点 |
|---|---|---|---|---|
| L0 | `segment_sequencer.sv` | `segment_sequencer.md` | 精读 | 分段访存的调度（P1 DMA 分段搬移的参照） |
| L1 | `ara_dispatcher.sv` | `ara_dispatcher.md` | 抓接口+状态机 | **P2 加 VME/SFU 指令解码** |
| L1 | `ara_sequencer.sv` | `ara_sequencer.md` | 精读 | **P2 VME 跨 lane 长延迟操作标记 + 记分板** |
| L1 | `axi_inval_filter.sv` | — | 精读（极短） | **P1 移除一致性补丁** |
| L1 | `cva6_accel_first_pass_decoder.sv` | — | 精读（极短） | CVA6 侧识别向量指令 → 加速器口 |
| L1 | `ctrl_registers.sv` | — | 精读 | DMA/SPM 控制寄存器的参照 |
| L1 | `lane/lane_sequencer.sv` | `lane/` | 抓接口+状态机 | P2 VME 的 lane 内调度 |
| L1 | `lane/operand_queue.sv` / `operand_requester.sv` | `lane/` | 抓接口 | **P2 VME 跨 lane 操作数投递** |
| L1 | `lane/simd_alu.sv` / `simd_mul.sv` / `simd_div.sv` | — | 只懂接口 | — |
| L1 | `lane/vector_regfile.sv` | `lane/` | 精读 | **P2 VME 的 A/B 矩阵操作数从 VRF 读（累加器在独立 tile，不走 VRF）** |
| L1 | `masku/masku_operands.sv`、`sldu/p2_stride_gen.sv`、`vlsu/addrgen.sv`、`vldu.sv`、`vstu.sv` | 对应子目录 | 抓接口 | addrgen 是 P1 SPM 地址映射的参照 |
| L2 | `lane/operand_queues_stage.sv` / `valu.sv` / `vmfpu.sv` | `lane/` | vmfpu 只懂接口 | **P2 SFU 插在 vmfpu/valu 旁边** |
| L2 | `vlsu/vlsu.sv` / `masku/masku.sv` | `vlsu/` `masku/` | 抓接口 | **masku 的 vrgather 是 VME all-to-all 参照** |
| L3 | `lane/vector_fus_stage.sv` | — | 抓接口 | lane 内功能单元汇聚层 |
| L4 | `lane/lane.sv` | `lane/` | 精读 | **P2 SFU 接入点、VRF 读写端口** |
| L5 | `ara.sv` | `ara.md` | 精读 | 顶层集成，加 VME 的实例化处 |
| L6 | `ara_system.sv` | `ara_system.md` | 精读 | **P1 去 inval_filter、加 SPM/DMA 的 AXI 接线** |
| L7 | `ara_soc.sv` | `ara_soc.md` | 精读 | **P1 地址映射/uncacheable 区间、SPM slave** |

> 另：`accel_dispatcher_ideal.sv` 是**测试用黄金模型**（不参与实际硬件），但它是"每条指令语义"的最直白描述，读 dispatcher 时拿它当字典对照。

## 四、模块清单（待逐模块填充，模板见 `模块笔记模板.md`）

| 模块 | 位置 | 状态 |
|---|---|---|
| ara_soc（SoC 顶层 + L2/UART/CTRL + crossbar） | `hardware/src/ara_soc.sv` | ✅ [ara_soc.md](modules/ara_soc.md) |
| ara_system（CVA6 + Ara + AXI 接线） | `hardware/src/ara_system.sv` | ✅ [ara_system.md](modules/ara_system.md) |
| ara（Ara 顶层） | `hardware/src/ara.sv` | ✅ [ara.md](modules/ara.md) |
| ara_dispatcher | `hardware/src/ara_dispatcher.sv` | ✅ [ara_dispatcher.md](modules/ara_dispatcher.md) |
| ara_sequencer | `hardware/src/ara_sequencer.sv` | ✅ [ara_sequencer.md](modules/ara_sequencer.md) |
| segment_sequencer | `hardware/src/segment_sequencer.sv` | 待填 |
| axi_inval_filter | `hardware/src/axi_inval_filter.sv` | 待填 |
| cva6_accel_first_pass_decoder | `hardware/src/cva6_accel_first_pass_decoder.sv` | ✅ [cva6_accel_first_pass_decoder.md](modules/cva6_accel_first_pass_decoder.md) |
| ctrl_registers | `hardware/src/ctrl_registers.sv` | ✅ [ctrl_registers.md](modules/ctrl_registers.md) |
| lane | `hardware/src/lane/lane.sv` | ✅ [lane.md](modules/lane.md) |
| lane_sequencer | `hardware/src/lane/lane_sequencer.sv` | ✅ [lane_sequencer.md](modules/lane_sequencer.md) |
| operand_requester / operand_queue / operand_queues_stage | `hardware/src/lane/` | ✅ [operand_requester.md](modules/operand_requester.md) / [operand_queue.md](modules/operand_queue.md) / [operand_queues_stage.md](modules/operand_queues_stage.md) |
| valu / vmfpu / simd_alu / simd_mul / simd_div | `hardware/src/lane/` | ✅ [valu.md](modules/valu.md) |
| vector_regfile | `hardware/src/lane/vector_regfile.sv` | 待填 |
| vector_fus_stage | `hardware/src/lane/vector_fus_stage.sv` | ✅ [vector_fus_stage.md](modules/vector_fus_stage.md) |
| vlsu（vlsu/vldu/vstu/addrgen） | `hardware/src/vlsu/` | ✅ [vlsu.md](modules/vlsu.md) |
| masku | `hardware/src/masku/` | ✅ [masku.md](modules/masku.md) |
| sldu | `hardware/src/sldu/` | 待填 |

## 五、改造点速查（读码时反复对照这三个锚点）

- **P1 去一致性 + 接 SPM/DMA**：`ara_system.sv` 里 `i_axi_inval_filter` 串在 Ara AXI 通路上、`i_system_mux` 汇两路 master；`ara_soc.sv` 里 `gen_usr_cva6_config()` 的 cached/non-idempotent 区间 + `routing_rules` 地址映射。改法：删 inval_filter、把 SPM 作为一个 AXI slave 挂进 xbar、在 CVA6 配置里标 uncacheable。
- **P2 加 VME**：`ara_dispatcher.sv`（新 op 解码 → `ara_op_e`）、`ara_sequencer.sv`（`vfu()`/`target_vfus()`/hazard，把矩阵指令标记为跨 lane 长延迟）、`lane/vector_regfile.sv` + `operand_requester.sv`（**A/B 矩阵操作数的跨 lane 取数**，累加器在独立 tile）、VRF striping + masku 的 vrgather（all-to-all 参照）。
- **P2 加 SFU**：照抄 `vmfpu.sv`/`valu.sv` 的接入方式，在 `lane/lane.sv` 的 `vector_fus_stage` 旁边挂一个新功能单元。
