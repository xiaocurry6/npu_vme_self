# ctrl_registers

- **文件路径**：`hardware/src/ctrl_registers.sv`（110 行）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：无（小模块，源码即文档）

## 1. 职责（一句话）

**AXI-Lite 可访问的控制寄存器组**，保存 Ara SoC 的**静态信息**：退出标志（exit）、DRAM 基址/长度、事件触发（event_trigger）、硬件计数器使能（hw_cnt_en）。挂在 `ara_soc` 的 `0xD000_0000`（CTRL 区）。

## 2. 端口 / 配置参数

**关键参数**：

| 参数 | 默认 | 含义 |
|---|---|---|
| `DataWidth` | 32 | 每个寄存器位宽 |
| `AddrWidth` | 32 | AXI 地址位宽 |
| `DRAMBaseAddr` / `DRAMLength` | 0 | DRAM 基址/长度（复位值用） |
| `axi_lite_req_t` / `axi_lite_resp_t` | logic | AXI-Lite 类型 |

**关键端口**：

- AXI-Lite：`axi_lite_slave_req_i` / `axi_lite_slave_resp_o`
- 控制寄存器输出（5 个，各 `[DataWidth-1:0]`）：`exit_o`、`dram_base_addr_o`、`dram_end_addr_o`、`event_trigger_o`、`hw_cnt_en_o`

## 3. 数据通路 vs 控制通路

**无数据通路**（纯寄存器），**控制通路**就是 AXI-Lite 读写：

```
AXI-Lite 写 ──> i_axi_lite_regs（axi_lite_regs 寄存器组，NumRegs=5）
               └─> reg_q_o = {hw_cnt_en, event_trigger, dram_end_address, dram_base_address, exit}
                    └─> 直接引出 5 个控制信号
```

- `i_axi_lite_regs`（第 78 行）是 PULP 的通用 AXI-Lite 寄存器模块，5 个 32-bit 寄存器。
- 每个寄存器的**只读/可写**属性由 `AxiReadOnly` 参数决定：`dram_base_addr`/`dram_end_addr` 是 **ro**（复位值 = DRAMBaseAddr / DRAMBaseAddr+DRAMLength），其余（exit、event_trigger、hw_cnt_en）是 **rw**。
- `exit_o` 有个特殊拼接（第 108 行）：`{exit, logic'(|wr_active_q[7:0])}` —— 把"低 8 字节是否正在写"的 1-bit 标志拼进 exit，用于触发 testbench 感知退出（见坑）。

## 4. 上下游依赖

- **上游**：`ara_soc`（`i_ctrl_registers`，经 `axi_dw_converter` + `axi_to_axi_lite` 从 xbar 接过来）。
- **下游**：`axi_lite_regs`（PULP 通用寄存器模块）。
- **关键 struct**：`axi_lite_req_t`/`axi_lite_resp_t`。

## 5. 改造点

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P1 加 DMA** | **不改 ctrl_registers**：DMA 的控制寄存器（doorbell/源/目的地址/stride/状态）应是**单独的新模块**，但**仿照 ctrl_registers 的模式**（`axi_lite_regs` + 地址区间 + ro/rw 属性） | ctrl_registers 是"AXI-Lite 静态寄存器"的模板，DMA 寄存器照它做 |
| **P1 SPM** | 不改；但若要暴露 SPM 容量/基址等静态信息给软件，可仿照 `dram_base_addr` 加一个 ro 寄存器 | 可选 |

## 6. 坑 / 注意事项

- **memory map 注释是错的**（第 46-50 行）：注释写 `[39:32] hw_cnt_en`、`[25:31] event_trigger`——`[25:31]` 是倒着写的（应为 `[31:24]`），`[39:32]` 也超出 5×4=20 字节的范围。**别照注释理解地址映射**，真实布局看 `reg_q_o` 的拼接顺序（从低到高：exit、dram_base_addr、dram_end_addr、event_trigger、hw_cnt_en）。
- **`exit_o` 的拼接很绕**：`exit_o = {exit, logic'(|wr_active_q[7:0])}`——`{exit(32bit), 1bit}` 是 33 bit，赋给 32-bit 的 `exit_o` 会被截断（丢最高位）。意图是让"写 exit 寄存器"这件事本身产生一个触发标志，但位宽/位序有微妙之处，改这里要仔细核对。
- **`dram_base_addr_o`/`dram_end_addr_o` 在 ara_soc 里是"Unused"**（`/* Unused */` 悬空）——它们是 ro 静态信息，当前没接出去用。
- **5 个寄存器都是 32-bit**（`DataWidth=32`），但 `hw_cnt_en_o` 实际在 ara_soc 里只用了 1 bit 语义（性能计数器使能）。
- **这是 SoC 顶层才有的东西**：它不在 Ara 核心的数据/控制流里，只是给 testbench/软件提供"退出仿真、开计数器、读 DRAM 地址"这些杂项控制。读 Ara 主流程时可以略过它。
