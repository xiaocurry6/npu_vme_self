# 单 Tile NPU 的 DMA 设计要点

> P1 设计草案 · 2026-12-13 · 基线为 CVA6 + Ara，默认 4 lanes
>
> 依据 [单 Tile NPU 设计规划](单Tile_NPU设计规划.md) §2.3–2.4、§3.2、§4.2、§5、§7 和下列模块笔记整理。文中“基线”指现有 RTL，“规划”指项目目标，“建议”供接口评审使用。寄存器名、地址和内部结构尚未冻结。

**P1 要跑通一次完整的数据往返。** CVA6 配置 DMA，把输入从 DDR 搬到 Tile SPM。Ara 从 SPM 取数、计算并写回。确认结果对 DMA 可见后，DMA 再将其搬回 DDR。这个流程可以先用现有 RVV 向量加法验证，无需等 VME 实现。

## 1. DMA 放在哪里

规划采用独立的 AXI master。DMA 有两个面向总线的接口，分别负责接收任务和搬运数据。

| 接口 | 谁发起访问 | 接到哪里 | 传什么 |
|---|---|---|---|
| 控制口，AXI-Lite slave | CVA6 | SoC 交叉开关下新增的 `DMA_CFG` 窗口，经位宽转换和 AXI-Lite 桥接入 | 描述符地址或搬移参数、启动、状态和中断确认 |
| 数据口，AXI master | DMA | 与 `ara_system` 并列，接入 `i_soc_xbar` | 描述符读取、源数据读取和目标数据写入 |

```text
CVA6 -> width converter ─┐
                         ├─ i_system_mux ──┐
Ara  -> VLSU ────────────┘                 │
                                           ├─ i_soc_xbar ─┬─ L2MEM
DMA AXI master ────────────────────────────┘              ├─ Tile SPM
                                                          ├─ DMA_CFG -> DMA AXI-Lite slave
                                                          ├─ UART
                                                          └─ CTRL
```

图中省略了 Ara 现有的失效过滤器和外设转换桥。**三路访存流量对应两个 xbar 入口**，CVA6 和 Ara 仍在 `ara_system` 内合并。DMA 只访问内存，P1 聚焦 DDR ↔ Tile SPM，给共享 L2 SPM 预留路径。基线的 `L2MEM` 是仿真主存，不能当成已实现的共享 L2 SPM。

| 模块笔记 | 对 DMA 设计的约束 |
|---|---|
| [ara_soc](../note/modules/ara_soc.md) · [ara_system](../note/modules/ara_system.md) | 在 SoC 层增加 DMA 和 SPM。保持 `i_system_mux` 的双输入结构，另行处理中断接线和共享地址的一致性。 |
| [ctrl_registers](../note/modules/ctrl_registers.md) | 独立实现 DMA 寄存器组，参考原有 AXI-Lite 接法，保留原 CTRL 的仿真退出、计数等功能。 |
| [ara_dispatcher](../note/modules/ara_dispatcher.md) · [ara_sequencer](../note/modules/ara_sequencer.md) | DMA 由 MMIO 触发，不增加向量指令、PE 或向量队列项。Ara 的记分板不会跟踪 DMA 对 SPM 的读写依赖。 |
| [vlsu](../note/modules/vlsu.md) · [lane](../note/modules/lane.md) · [operand_queue](../note/modules/operand_queue.md) | Ara 继续用 `vle` / `vse` 在 SPM 与 VRF 间搬运。DMA 按内存字节顺序复制，无需处理 lane 排列、EEW 或 VRF 端口。P2 的 `vtle` / `vtse` 负责矩阵 tile 与内存之间的访问。 |

## 2. 接入现有 RTL 时要改什么

### 2.1 交叉开关和地址空间

按上图为 SPM 和 DMA 控制口各分配独立窗口，建议同步修改 [ara_soc.sv 的地址与互联定义](../ara/hardware/src/ara_soc.sv#L67)。

| 项目 | 基线 | 按本方案接入后 |
|---|---|---|
| 发起端 | `NrAXIMasters = 1` | 改为 2，`NoSlvPorts` 随之变为 2。将 `slv_ports_req_i` / `slv_ports_resp_o` 接到两组请求和响应，分别接系统口和 DMA 数据口。 |
| 目标端 | `NrAXISlaves = 3`，已有 `L2MEM`、`UART`、`CTRL` | 新增 `SPM` 和 `DMA_CFG` 后共 5 个。更新 `axi_slaves_e`、计数表达式、`routing_rules`，核对 `NoMstPorts` 和 `NoAddrRules`。 |
| 位宽 | 地址 64 bit，系统数据宽度 `32 × NrLanes` | 4 lanes 时数据口为 128 bit，即 16 B/拍。控制口可沿用 [CTRL 桥接链](../ara/hardware/src/ara_soc.sv#L375) 的 64 bit AXI-Lite。 |
| 地址区间 | 主存 `[0x8000_0000, 0xC000_0000)`，UART 和 CTRL 分别从 `0xC000_0000`、`0xD000_0000` 开始，各 4 KiB | 为两个新窗口选不重叠的区间，统一更新硬件译码、CVA6 区域属性和软件地址定义。限制 DMA 数据口只能访问指定的内存区，避免访问外设或误触发自己的 doorbell。 |

**AXI ID 需要单独核对。** [当前宽度公式](../ara/hardware/src/ara_soc.sv#L99) 为 `AxiSocIdWidth = AxiIdWidth - $clog2(NrAXIMasters)`，`AxiCoreIdWidth = AxiSocIdWidth - 1`。保持顶层 `AxiIdWidth = 5` 时，新增 DMA 会使这两个值分别从 5、4 变为 4、3。原来只有一个入口，`system_*` 和 `soc_wide_*` 的 ID 恰好等宽。扩展后需按两级仲裁逐段核对 mux 输出、xbar 输入和输出端、外设桥和 CVA6 配置。用两个 master 同时发出相同本地 ID 的请求，验证 R/B 响应返回正确的发起端。

**仿真容量也有限制。** [i_dram](../ara/hardware/src/ara_soc.sv#L242) 用单端口 SRAM 模拟主存。默认 4 lanes 时实际容量为 `(2^22 / 4) × 16 B = 16 MiB`，地址译码窗口为 1 GiB。仿真分配描述符和张量时须避开程序占用区及高位截断造成的地址别名。

### 2.2 缓存、地址翻译和中断

- **Tile SPM**　在 [gen_usr_cva6_config()](../ara/hardware/src/ara_soc.sv#L451) 中将其排除在 `CachedRegion*` 之外。`DMA_CFG` 按有副作用的 MMIO 配置，参照 UART/CTRL 的 `NonIdempotent*`。不可缓存和非幂等是两种不同属性。
- **DMA 地址**　建议 P1 描述符使用 DMA 可见的物理地址。当前 Ara 可通过 CVA6 MMU 翻译访存地址，独立的 DMA 数据口没有这条连接。软件需提供有效映射并保证传输期间地址稳定，不能直接提交进程虚拟指针。
- **共享 DRAM**　规划允许描述符放在可缓存 DRAM。CPU 写完描述符或输入后，驱动须保证 DMA 能读到最新内容，再写 doorbell。DMA 写回后，CPU 读取前须处理可能过期的缓存副本。可先划出不可缓存的共享缓冲区，或使用平台支持的缓存维护及排序机制。仅做访问排序无法清除旧缓存副本。
- **原有一致性逻辑**　[i_axi_inval_filter](../ara/hardware/src/ara_system.sv#L195) 只观察 Ara 的写流量，覆盖不到新 DMA。先核查 CVA6、Ara 与 DMA 仍共享哪些可缓存地址，再决定是否移除原有失效过滤、写直达和串行化约束。
- **中断**　[i_ariane.irq_i](../ara/hardware/src/ara_system.sv#L144) 目前接零。轮询可用于早期调试。P1 验收还需把 DMA 的完成和错误中断从 SoC 接到 CVA6，明确中断源映射、使能、清除及驱动处理流程。

## 3. 一次搬移任务如何描述

规划要求支持连续搬移、二维和三维步长、描述符链以及异步完成通知。建议让寄存器直配和内存描述符共用一套任务字段，前者便于单步调试，后者用于连续搬运多个张量分块。

| 建议字段 | 含义和单位 |
|---|---|
| `src_addr`、`dst_addr` | 源和目的首字节地址。地址所在区域决定搬入或搬出。 |
| `row_bytes` | 每行实际复制的字节数，排除行尾填充。 |
| `rows`、`planes` | 每面行数、总面数。1D 时两者都为 1，2D 时 `planes = 1`。 |
| `src_row_stride`、`dst_row_stride` | 相邻两行起始地址之差，以字节计，两端独立。 |
| `src_plane_stride`、`dst_plane_stride` | 相邻两面起始地址之差，以字节计，两端独立。 |
| `next`、`flags` | 下一描述符地址、链结束标记和中断请求。需约定链尾编码、描述符对齐和异常终止规则。 |

对每一面 `p`、每一行 `r`，地址生成器按下式生成一段连续复制任务。总有效字节数为 `planes × rows × row_bytes`。

```text
src = src_addr + p × src_plane_stride + r × src_row_stride
dst = dst_addr + p × dst_plane_stride + r × dst_row_stride
复制 [src, src + row_bytes) 到 [dst, dst + row_bytes)
```

### 搬移示例 · 从 DDR 取一个 3 × 16 的 FP16 分块

原矩阵每行有 64 个 FP16，共 128 B。每行只取 16 个元素，共 32 B。设 `D` 和 `S` 分别为 DDR、SPM 中按 4 KiB 对齐的参考地址，首行从 `D + 0xFF0` 开始，目标从 `S` 开始。

| 行号 | DDR 行首 | SPM 行首 | 有效长度 |
|---|---|---|---|
| 0 | `D + 0xFF0` | `S + 0x00` | 32 B |
| 1 | `D + 0x1070` | `S + 0x20` | 32 B |
| 2 | `D + 0x10F0` | `S + 0x40` | 32 B |

一条 2D 描述符设置 `rows = 3`、`planes = 1`、`row_bytes = 32`、源行步长 128、目的行步长 32。**每行复制 32 B，源端行间跳过 96 B，SPM 三行共得到连续的 96 B。** 第 0 行的源地址距离 4 KiB 边界只有 16 B，所以读侧要拆成两段各 16 B。写侧没有跨界，可以合成一个两拍的 burst。行步长决定下一行在哪里，burst 切分只影响这一行如何传输。

## 4. DMA 内部如何执行

建议把控制与搬运拆开，按以下分工实现。模块边界可随时序和面积评估调整。

| 环节 | 主要职责 | 关键约束 |
|---|---|---|
| MMIO 寄存器 | 接收参数或 `DESC_PTR`、`DOORBELL`，提供 `BUSY`、`DONE`、`ERROR`、`IRQ_EN` 和中断确认 | 参考 [ctrl_registers.sv](../ara/hardware/src/ctrl_registers.sv#L78) 的 `axi_lite_regs`。按有效写事件启动一次，锁存本次配置。硬件更新状态需另接写入逻辑。 |
| 描述符控制 | 取描述符、校验范围、按链执行 | 检查零长度、地址溢出、越界和非法链指针。忙时重复启动不得覆盖在途任务，链出错时保留失败位置。 |
| 地址生成与拆包 | 将面、行展开为连续区段，分别生成 AXI 读写 burst | 参考 [addrgen.sv](../ara/hardware/src/vlsu/addrgen.sv#L655)。INCR burst 最多 256 拍且不能跨 4 KiB，源和目的分别检查。 |
| 读写引擎与数据 FIFO | AR/R 从源取数，FIFO 暂存，AW/W 向目的写数，B 接收写响应 | 处理独立反压。源、目的偏移不同时重排有效字节，首尾拍用 `WSTRB` 保护相邻数据。限制在途量，避免 FIFO 溢出及读写相互等待。 |
| 完成与异常 | 统计剩余字节及未返回的响应，更新状态并按使能触发中断 | 检查 `RRESP`、`BRESP`。出错后停止发新任务，完成已承诺的总线握手并收齐响应，记录错误类型和位置，标记可能已部分写入的目标。 |

**软件提交顺序**　先准备数据和描述符，确保对 DMA 可见，再写 `DESC_PTR` 或直配参数，最后写 `DOORBELL`。提交后 CVA6 可继续处理其他任务。驱动通过轮询或中断获取结果，读取状态并确认事件。DMA 使用期间，软件不得改写在途描述符或复用对应的缓冲区。

**完成判据**　最后一拍 W 被接受后，仍可能有写响应尚未返回。建议仅在全部有效字节已传输、相关读写响应已收齐且无错误、目标写入满足约定的可见性条件后，才报告任务成功。区分“单描述符完成”和“整条链完成”，并约定状态保持及清除方式，避免软件漏掉短脉冲。

## 5. DMA 与 Ara 如何交接缓冲区

输入、权重和输出各自分配 ping/pong 两组缓冲区。调度器跟踪每一块的使用者，避免 DMA 和 Ara 同时改写同一块数据。

| 交接方向 | 允许下一步操作的条件 |
|---|---|
| DMA 搬入 → Ara 读输入 | 输入和权重都已成功搬入，数据对 Ara 可见。 |
| Ara 读输入 → DMA 覆盖输入 | Ara 已完成对该 SPM 块的最后一次读取。若后续仅使用 VRF 中的副本，可提前复用 SPM。 |
| Ara 写输出 → DMA 搬出 | `vse` 或后续 `vtse` 已成功写回，结果对 DMA 可见。仅完成算术运算或发出存储指令都不够。 |
| DMA 搬出 → Ara 复用输出 | DMA 已读完该块。初版可保守地等待整次搬出成功，再释放缓冲区。 |

例如，Ara 计算第 `k` 块时，DMA 可以预取第 `k+1` 块，也可以搬出已就绪的第 `k−1` 块。单通道实现可把两项 DMA 任务排队执行。双缓冲提供重叠机会，实际收益还取决于 SPM 端口、bank 冲突和 xbar 仲裁。

**需要联调的同步点**　[VSTU](../ara/hardware/src/vlsu/vstu.sv#L425) 的 `store_complete_o` 用于向量指令完成记账，异常路径也会拉高，且当前代码尚未处理 B 通道错误。硬件与驱动需共同定义“存储成功且对 DMA 可见”的等待方式，并在多 burst、延迟响应和异常场景下验证。不能直接将该脉冲接到 DMA 启动端。

## 6. 实现顺序与验收

建议按以下顺序联调。第一步用于尽早验证互联，后续各项覆盖规划中的 P1 能力。

1. **最小往返**　先实现单任务、对齐的 1D 复制和状态轮询，验证 DDR → SPM → DDR，逐字节比较数据并检查目标前后的保护字节。
2. **接入 Ara**　基于 [vec_add_demo](../ara/apps/vec_add_demo/main.c) 改写测试，将向量读写指针改到 SPM。DMA 分别搬入 `a`、`b` 各 32 B，RVV 在 SPM 上执行 `vle32 → vadd → vse32`，同步后 DMA 搬出 `c` 的 32 B。逐项应为 `[11, 22, 33, 44, 55, 66, 77, 88]`，总和为 396。
3. **补齐张量搬移**　独立 testbench 用逐行复制的软件模型比对 1D/2D/3D、链表顺序和上面的跨界例子。覆盖源目的不同偏移、非整拍长度、长 burst、随机反压和多笔在途请求。
4. **验证系统交接**　检查 SPM 绕过 L1 D$、共享 DRAM 的可见性、同 ID 并发响应、完成和错误中断及清除。注入非法地址、读写错误和链中途失败，确认能退出错误状态并启动下一次任务。
5. **测量重叠收益**　用多块数据对比串行和双缓冲运行周期。分别记录搬入和搬出的有效字节数、DMA 忙周期、SPM 等待与 Ara 等待。以每块有效字节数除以可重叠的计算时间，估计所需带宽，再与实测比较。128 bit 接口的 16 B/拍仅表示单个数据通道满拍时的传输量。

## 7. 进入详细设计前优先确定

- [ ] **地址与互联**　SPM 容量、端口与 bank 数，SPM 和 DMA 控制窗口基址，DMA 可访问区间，两级 AXI ID 分配。
- [ ] **软硬件接口**　直配与描述符模式的取舍，寄存器偏移和访问属性，字段位宽、步长符号、链尾编码、启动及错误恢复规则。
- [ ] **同步与中断**　共享缓冲区的缓存策略，Ara 存储到 DMA 读取的完成保证，IRQ 路径、确认方式与驱动等待接口。
- [ ] **吞吐与成本**　结合分块大小、实测延迟和并发仲裁确定 FIFO 深度、最大 burst、在途事务数，以及是否需要独立的搬入和搬出通道。
