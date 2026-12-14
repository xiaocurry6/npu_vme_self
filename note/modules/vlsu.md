# vlsu

- **文件路径**：`hardware/src/vlsu/vlsu.sv`（324 行）
- **依赖层**：Level 2（`Bender.yml`，含 Level 1 的 `addrgen`/`vldu`/`vstu`）
- **官方文档**：`docs/source/modules/vlsu/vlsu.md`

## 1. 职责（一句话）

Ara 的**向量访存单元**，专门执行向量 load/store，独立于 CVA6 的标量 LSU。它的 **AXI 口就是 Ara 对外的唯一 AXI 口**（`ara.sv` 直接引出）。是 **P1 改存储通路（SPM 直连）的主战场**。

## 2. 端口 / 配置参数

**关键参数**：`NrLanes` / `VLEN` / `vaddr_t` / `pe_req_t` / `pe_resp_t` / `CVA6Cfg` / `exception_t` / `AxiDataWidth` / `AxiAddrWidth` + 一堆 `axi_*_t`（AR/R/AW/W/B/req/resp 类型）。

**关键端口**：

- **AXI**：`axi_req_o` / `axi_resp_i`（就是 Ara 的 AXI 口）
- 对 **sequencer**：`pe_req_i`/`valid_i`、`pe_req_ready_o[1:0]`（**load(0)/store(1) 各一个**）、`pe_resp_o[1:0]`
- 对 **dispatcher**：`core_st_pending_i`、`load_complete_o`/`store_complete_o`/`store_pending_o`
- 对 **lane**：`stu_operand_i`（存数操作数）、`addrgen_operand_i`（地址生成操作数）、`ldu_result_*`（载入写回）
- 对 **MASKU**：`mask_i`/`mask_valid_i`、`vldu_mask_ready_o`/`vstu_mask_ready_o`
- **MMU（SV39）**：`en_ld_st_translation_i`、`mmu_req_o`/`mmu_vaddr_o`/`mmu_paddr_i`/`mmu_exception_i` 等
- 其它：`addrgen_ack_o`/`addrgen_exception_o`/`addrgen_fof_exception_o`、`lsu_current_burst_exception_o`、`lsu_ex_flush_i`/`lsu_ex_flush_done_o`

## 3. 数据通路 vs 控制通路

**数据通路**（load 和 store 两条，都经 addrgen 产生地址）：

```
Load:  addrgen ── AR 地址请求 ──> AXI ── R 数据返回 ──> vldu ── ldu_result_* ──> lane VRF
Store: addrgen ── AW 地址请求 ──> AXI
       lane ── stu_operand ──> vstu ── W 写数据 ──> AXI ── B 响应 ──> vstu
```

**三个子模块分工**（关键）：

| 子模块 | 负责 | AXI 通道 |
|---|---|---|
| `addrgen`（`i_addrgen`） | 地址生成 + MMU 翻译 + 异常检测 | 发 **AR/AW**（地址） |
| `vldu`（`i_vldu`） | 收读数据 → 转每 lane 写回 | 收 **R** |
| `vstu`（`i_vstu`） | 收每 lane 操作数 → 发写数据 | 发 **W**、收 **B** |

- 三者通过 `axi_addrgen_req`（addrgen 生成的地址请求）共享：`vldu` 和 `vstu` 都 consume 这个地址请求。
- `i_axi_cut`（AXI 解耦）：在 AXI 口加一级 slice，隔离内部缓冲和时序。
- `lsu_current_burst_exception_o = stu_current_burst_exception | ldu_current_burst_exception`（burst 异常聚合）。

## 4. 上下游依赖

- **上游**：`ara`（例化它，传 AXI 口、`pe_req`、MMU 接口）。
- **下游**：`addrgen`、`vldu`、`vstu`。
- **关键 struct**：`pe_req_t`/`pe_resp_t`（sequencer 派发/响应）、`addrgen_axi_req_t`（地址请求）。

## 5. 改造点（P1 主战场 + P2 tile 搬运接入点）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P1 SPM 直连（uncacheable）** | `addrgen` 的地址生成 + `en_ld_st_translation_i`（是否走 MMU 翻译）：SPM 是物理地址直连时，可能要 **bypass SV39 翻译** | VLSU 发起向量 load/store，目标从 DRAM 改成 SPM |
| **P1 去掉一致性补丁** | 本模块**不直接改**（一致性补丁在 `ara_system` 的 `axi_inval_filter`）；但删除后 VLSU 的写直达 SPM，无 cache 副本问题 | 文件头注释"no guarantees regarding coherence"就是那个旧一致性问题的来源 |
| **P1 带宽** | `AxiDataWidth`（=`32*NrLanes`）决定 VLSU 访存带宽，VME 访存需求大时要重新评估 | 这是 roofline 模型里"计算访存"那一路 |
| **P2 tile 访存（`vtle`/`vtse`，内存↔tile）** | **可复用 `addrgen` + AXI 口**，但要加一条 **tile 数据通路**（对端是 VME 的 tile，不是 lane VRF）。两条路：① **复用 vlsu**——加"tile load/store"子模块（仿 vldu/vstu），数据接 tile；② **VME 自带 AXI master**——vlsu 完全不动，但 ara 会多一个 AXI 口 | vtle/vtse 是 unit-stride 连续、无 mask、自然对齐，比 vle/vse 简单，只需 addrgen 的连续地址模式；TSS 解析在 VME 单元做（tile 布局是 VME 内部状态）。两方案权衡见"坑" |
| **P2 tile↔VRF（`vtmv.v.t`/`vtmv.t.v`）** | **不在 vlsu 改**：这是跨 lane VRF↔tile 的**数据搬移（非访存）**，应仿 SLDU/MASKU 放进 VME 单元走 all-to-all | 注意区分：`vtmv.*` 是"搬移"不是"访存"，别混进 vlsu；它跟 vle/vse/vtle/vtse 性质不同 |

## 6. 坑 / 注意事项

- **文件头注释直接点明了旧一致性问题的根源**："There are no guarantees regarding concurrency and coherence with Ariane's own load/store unit"——VLSU 绕过 CVA6 L1 D$ 直连内存，所以原设计靠 write-through + invalidation filter 兜底。**P1 换成 SPM uncacheable 后这句注释对应的补丁可以删**。
- **`pe_req_ready_o` 和 `pe_resp_o` 是 `[1:0]`**：`[0]`=load（VLDU）、`[1]`=store（VSTU），两个 unit 是独立的 PE（对应 `OffsetLoad=0`、`OffsetStore=1`）。
- **addrgen 同时服务 load 和 store**：`ldu_axi_addrgen_req_ready` 和 `stu_axi_addrgen_req_ready` 双 ready 握手，地址生成单元被两个 unit 共享。
- **MMU 接口"可能 overcomplete"**：源码注释明确说"this is everything the MMU can provide, it might be overcomplete for Ara and some signals be useless"——有些 MMU 信号 Ara 用不上。
- **MMU 翻译有周期约束**：`mmu_dtlb_hit_i`/`mmu_dtlb_ppn_i` 是"请求同拍"返回（DTLB 命中），`mmu_valid_i`/`mmu_paddr_i`/`mmu_exception_i` 是"下一拍"返回（需走页表时）。`addrgen` 要正确处理这个两段时序。
- **`en_ld_st_translation_i` 是 `acc_mmu_en` 打一拍**（`ara.sv` 里 `FF(acc_mmu_en_q, acc_mmu_en, ...)`），关掉 OS 支持时这条路径接死，地址不做翻译。
- **store 异常有 flush 机制**：`lsu_ex_flush_i`/`lsu_ex_flush_done_o` 支持 store 异常时清空流水。
- **P2 tile 访存要不要给 VME 单独 AXI 口（关键决策）**：① 复用 vlsu（情况 A）→ 仍只有一个 AXI 口，拓扑不变，但 VLSU 和 VME 共享带宽（mux 仲裁串行）；② VME 自带 master（情况 B）→ ara 有两个 AXI 口，要么内部 mux 合并成一个口出去、要么两个口都上 `i_soc_xbar`（多 master 并行、带宽好但接线多）。**建议先复用 vlsu，roofline 算出 tile 搬运和向量 load/store 的并发带宽不够再拆口**——和 DMA 的"先合并后拆口"策略一致。
