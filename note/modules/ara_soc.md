# ara_soc

- **文件路径**：`hardware/src/ara_soc.sv`（625 行）
- **依赖层**：Level 7（`Bender.yml` 里最高层，SoC 顶层）
- **官方文档**：`docs/source/modules/ara_soc.md`

## 1. 职责（一句话）

Ara 的**顶层"假 SoC"（dummy SoC）**：把 `ara_system`（CVA6+Ara）、L2 SRAM（伪装成 DRAM）、假 UART、控制寄存器、AXI crossbar 拼在一起，提供一个能独立跑 Linux/RVV 程序的仿真环境，也是 P1 起加 SPM/DMA 的顶层接线处。

## 2. 端口 / 配置参数

**关键参数**（影响行为）：

| 参数 | 默认/取值 | 含义 |
|---|---|---|
| `NrLanes` / `VLEN` | 0（由外部传） | 向量 lane 数 / 向量位宽 |
| `AxiDataWidth` | `32*NrLanes` | 系统 AXI 数据位宽（宽口，避免多 bank 互联） |
| `AxiAddrWidth` / `AxiIdWidth` / `AxiUserWidth` | 64 / 5 / 1 | AXI 地址/ID/用户位宽 |
| `AxiRespDelay` | 200 ps | 门级仿真的响应延迟 |
| `L2NumWords` | `(2**22)/NrLanes` | 伪 DRAM 容量（默认 4MiB/lane，总容量随 lane 数不变） |

**关键端口**：

- 时钟复位：`clk_i`、`rst_ni`
- 仿真控制：`exit_o`（仿真结束标志，testbench 感知）、`hw_cnt_en_o`（性能计数器使能）
- DFT：`scan_enable_i`、`scan_data_i`、`scan_data_o`
- UART APB：`uart_paddr_o/psel_o/penable_o/pwrite_o/pwdata_o`（出）、`uart_prdata_i/pready_i/pslverr_i`（入）

## 3. 数据通路 vs 控制通路

**数据通路**（一条线，全 AXI）：

```
i_system (ara_system: CVA6+Ara)
   └─ system AXI (wide = 32*NrLanes bit)
        └─ i_soc_xbar (axi_xbar, 1 master / 3 slaves)
             ├─ L2MEM  (0x8000_0000, 1GB) → i_l2mem_atop_filter → i_axi_to_mem → i_dram (tc_sram)
             ├─ UART   (0xC000_0000)      → i_axi_slave_uart_dwc → i_axi_to_axi_lite_uart → i_axi_lite_to_apb_uart
             └─ CTRL   (0xD000_0000)      → i_axi_slave_ctrl_dwc → i_axi_to_axi_lite → i_ctrl_registers
```

**控制通路**：本模块**无状态机**，是纯例化 + 组合逻辑；唯一的"逻辑"是 `gen_usr_cva6_config()` 函数——它动态生成 CVA6 的配置（见改造点）。

## 4. 上下游依赖

- **上游**：无（顶层），被 testbench `ara_tb.sv` / `ara_tb_verilator.sv` 例化。
- **下游**：`ara_system`（CVA6+Ara 集成，Level 6）、`axi_xbar`、`tc_sram`、`ctrl_registers`、UART 转换链（`axi_dw_converter` → `axi_to_axi_lite` → `axi_lite_to_apb`）。
- **关键 struct**：`AXI_TYPEDEF_ALL(...)` 生成的 `system_req_t/resp_t`、`soc_wide_req_t/resp_t`、`soc_narrow_req_t/resp_t` 等。

## 5. 改造点（最重要）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P1 接 SPM** | `routing_rules`（第 152 行）加一条 SPM 区间规则；`NrAXISlaves`（第 74 行）从 3 改成 4，`axi_slaves_e` 枚举加 `SPM` | SPM 作为第 4 个 AXI slave 挂进 `i_soc_xbar` |
| **P1 SPM 标 uncacheable** | `gen_usr_cva6_config()`（第 451 行）里的 `CachedRegionAddrBase`/`CachedRegionLength`：SPM 区间**不加进** cached region，或加进 `NonIdempotentAddrBase` | 当前只有 DRAM 标 cached，SPM 要排除在外 |
| **P1 加 DMA master** | `NrAXIMasters`（第 67 行）从 1 改成 2（CVA6+Ara 和 DMA）；`i_soc_xbar` 的 `XBarCfg.NoSlvPorts` 同步改 | DMA 作为独立 AXI master 汇入 crossbar |
| **P2 VME/SFU** | 本模块**不直接改**（在 `ara.sv` 内部）；但要留意 `AxiDataWidth = 32*NrLanes` 是否满足 VME 的访存带宽 | VME 是跨 lane 计算单元，访存仍走 VLSU |

## 6. 坑 / 注意事项

- **"L2 cache" 是名字骗人**：注释说含 "a L2 cache"，实际 `i_dram` 是 `tc_sram`（单口 SRAM 伪装的 DRAM），文件里叫 "DRAM" 是历史叫法。**不支持原子操作**——`i_l2mem_atop_filter`（`axi_atop_filter`）把 ATOP 过滤掉了。
- **`NrAXIMasters = 1` 的注释很怪**：原文写 "Actually masters, but slaves on the crossbar"（从 crossbar 角度看它是 slave）。读的时候别被注释绕晕：现在的拓扑就是 **1 个 master（ara_system 出口）→ 3 个 slave**。
- **`L2NumWords` 与 `NrLanes` 反比**：`(2**22)/NrLanes`，保证总容量恒定（4MiB/lane × lane 数），别误以为是"每个 lane 都 4MiB"。
- **CVA6 配置是本模块最关键的隐藏逻辑**：`gen_usr_cva6_config()` 里 cached 区（`CachedRegionAddrBase={DRAMBase}`）、non-idempotent 区（UART/CTRL）、execute 区（DRAM/BootROM/Debug）三套 region 规则，就是 P1 "SPM 标 uncacheable" 的落点——**当前张量数据默认走 cache，P1 要把它从 cached 世界挪到 SPM 世界**。
- **门级仿真有额外 `i_system_cut`（axi_cut）+ `#delay`**：只在 `TARGET_GATESIM` 下生效，RTL 仿真（Verilator）不经过这条路径，别在普通仿真里找它。
- **断言区**（第 586-624 行）：校验 NrLanes/VLEN/AXI 位宽非零、以及 Ara 的 FPU 精度要求 CVA6 也开（比如 Ara 要 double 时 CVA6 必须 RVD），改配置时这些断言会先报警。
