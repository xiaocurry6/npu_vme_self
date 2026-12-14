# ara_system

- **文件路径**：`hardware/src/ara_system.sv`（291 行）
- **依赖层**：Level 6（`Bender.yml`，仅次于 SoC 顶层）
- **官方文档**：`docs/source/modules/ara_system.md`

## 1. 职责（一句话）

把标量核 **CVA6** 和向量加速器 **Ara** 集成在一起，并做三条 AXI 接线：**位宽转换**（CVA6 窄口变宽）、**一致性过滤**（inval_filter，P1 要删）、**流量合并**（两路 master 合成一路）。是"缓存世界"和"访存世界"交汇的核心。

## 2. 端口 / 配置参数

**关键参数**：

| 参数 | 默认 | 含义 |
|---|---|---|
| `NrLanes` / `VLEN` | 0 / 0 | 传给 Ara 的向量配置 |
| `CVA6Cfg` | 模板配置 | 传给 CVA6 的完整配置（由 ara_soc 的 `gen_usr_cva6_config()` 生成） |
| `AxiNarrowDataWidth` | 64 | CVA6 的窄口位宽 |
| `AxiWideDataWidth` | `64*NrLanes/2`（=32*NrLanes） | 宽口位宽，= ara_soc 传进来的 `AxiDataWidth` |
| `AxiIdWidth` | 6 | AXI ID 位宽 |
| 一堆 type 参数 | — | `cva6_to_acc_t`/`acc_to_cva6_t`（加速器接口）、`acc_mmu_*_t`（MMU 接口）、各 AXI typedef |

**关键端口**：

- 时钟复位：`clk_i`、`rst_ni`
- CVA6 启动：`boot_addr_i`（初始取指地址）、`hart_id_i`
- DFT：`scan_enable_i` / `scan_data_i` / `scan_data_o`
- 对外唯一 AXI 口：`axi_req_o` / `axi_resp_i`（合并后的一路 system AXI）

## 3. 数据通路 vs 控制通路

**数据通路**（两条 AXI 汇成一条）：

```
CVA6 (i_ariane) ── 窄 AXI 64bit ──> i_ariane_axi_dwc (axi_dw_converter) ── 宽 AXI ─┐
                                                                                     ├─> i_system_mux (axi_mux, 2slv/1mst) ──> axi_req_o
Ara (i_ara)     ── 宽 AXI ──> i_axi_inval_filter (axi_inval_filter) ── 宽 AXI ──────┘
```

**控制通路**（两条，都走加速器接口 cvxif）：

```
CVA6 ── acc_req (cvxif) ──> Ara            （向量指令下发）
CVA6 <── acc_resp (cvxif) ── Ara           （结果/异常回传）
CVA6 <── inval_valid/inval_addr ── inval_filter ── 打包进 acc_resp（L1 D$ 失效）
```

- 无状态机，纯例化 + 组合逻辑（`pack_inval` 那个 `always_comb` 是唯一的逻辑块）。
- `IDEAL_DISPATCHER` 宏：定义时把 CVA6 换成 `accel_dispatcher_ideal`（理想模型，测试用）。

## 4. 上下游依赖

- **上游**：`ara_soc`（例化它，传入 CVA6 配置、AXI typedef、boot_addr）。
- **下游**：`cva6`（标量核）、`ara`（向量核）、`axi_dw_converter`、`axi_inval_filter`、`axi_mux`。
- **关键接口 struct**：`cva6_to_acc_t`（CVA6→加速器）、`acc_to_cva6_t`（加速器→CVA6，含被打包进来的 invalidation 字段）。

## 5. 改造点（最重要）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P1 删一致性补丁** | 删 `i_axi_inval_filter`（第 195-221 行）+ `pack_inval` 组合逻辑（第 102-109 行）+ `acc_cons_en`/`inval_*` 信号；Ara 的 `ara_axi_req` 直接接 `i_system_mux` | 设计规划 2.3 节：SPM 标 uncacheable 后这套"write-through + invalidation"整条删除 |
| **P1 SPM uncacheable** | 本模块**不直接改**（cached region 在 ara_soc 的 `gen_usr_cva6_config()`） | 但删 inval_filter 后，Ara 的访存通路直连 mux，才能配合 SPM 直通 |
| **P1 加 DMA** | 本模块**不改**（DMA 加在 ara_soc 层，作为 `i_soc_xbar` 的第 2 个 master） | `i_system_mux` 仍保持 2 路（CVA6+Ara） |
| **P2 VME/SFU** | 本模块**不直接改**（指令解码在 ara_dispatcher、执行在 ara 内部） | 但要注意：VME 跨 lane 取数若增加访存带宽需求，可能动 `AxiWideDataWidth` |

## 6. 坑 / 注意事项

- **"Ariane" 是 CVA6 的旧名**：代码里 `i_ariane`、`ariane_axi_*` 全指 CVA6（Ariane 是 CVA6 前身），别当两个东西。
- **一致性靠"三件套"**（官方文档第 27-30 行）：① 访存经单一总线串行化；② CVA6 L1 D$ 是 write-through；③ inval_filter 在 Ara 的 AW 通道上 snoop、失效 CVA6 里可能过期的 cache line。**P1 要三件套一起拆**，不是只删 inval_filter 一个。
- **`AxiWideDataWidth = 64*NrLanes/2` 写法怪但就是 `32*NrLanes`**：等于 ara_soc 传进来的 `AxiDataWidth`，只是 Ara 仓库里沿用的历史公式，别被 `/2` 吓到。
- **MMU 是 CVA6 共享给 Ara 的**：Ara 的 VLSU 做地址翻译时，通过 `acc_mmu_*` 接口回 CVA6 的 MMU（sv39）。OS 支持（`OSSupport=1`）才启用这条路径，`ara.sv` 里 `en_ld_st_translation` 控制。
- **`IDEAL_DISPATCHER` 宏是测试专用**：定义后 CVA6 被换成"理想指令发射器"（一个装着程序动态指令 trace 的 FIFO），用来单独 benchmark Ara、排除 CVA6 的影响。读代码看到 `ifdef IDEAL_DISPATCHER` 分支别困惑，正常 RTL 仿真走 `else` 分支（真 CVA6）。
- **`hart_id` 写死支持最多 8 核**（`assign hart_id = {'0, hart_id_i}`），但当前单核（`hart_id_i` 接 0），不用管多核。
