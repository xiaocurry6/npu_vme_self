# ara_dispatcher

- **文件路径**：`hardware/src/ara_dispatcher.sv`（**3803 行**，Ara 里最大的模块）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：`docs/source/modules/ara_dispatcher.md`

## 1. 职责（一句话）

Ara 的**指令解码器 + 合法性检查器 + 向量 CSR 管理器**：从 CVA6 收 `acc_req`，解码 RVV 指令、检查合法性、维护 `vl/vtype/vstart/vxrm/vxsat` 五个向量 CSR、必要时注入字节重排微操作，最后生成 `ara_req` 发给 sequencer。**P2 加 VME/SFU 指令解码就在这里改。**

## 2. 端口 / 配置参数

**关键参数**：`NrLanes` / `VLEN` / `CVA6Cfg` / `FPUSupport` / `FPExtSupport` / `FixPtSupport` / `SegSupport` / `ara_req_t` / `ara_resp_t` / `accelerator_req_t` / `accelerator_resp_t`。

**关键端口**：

- 对 **CVA6**：`acc_req_i`（`accelerator_req_t`，收指令）、`acc_resp_o`（`accelerator_resp_t`，回结果/异常）
- 对 **sequencer**：`ara_req_o`/`ara_req_valid_o`/`ara_req_ready_i`（下发解码后的请求）、`ara_resp_i`/`ara_resp_valid_i`/`ara_idle_i`（收后端完成/空闲）
- 对 **lane**：`vxsat_flag_i`（定点饱和）、`alu_vxrm_o`（舍入模式）、`fflags_ex_i`/`fflags_ex_valid_i`（FP 异常）
- 对 **VSTU**：`core_st_pending_o`、`load_complete_i`/`store_complete_i`/`store_pending_i`
- 其它：`lsu_ex_flush_o`/`lsu_ex_flush_done_i`（store 异常 flush）

## 3. 数据通路 vs 控制通路

**控制通路**（核心是 FSM + 一个巨大的解码 `always_comb`）：

```
acc_req_i（CVA6 指令）
  └─> p_decoder（第 373 行的巨型 always_comb，约 3400 行：解码 + 合法性检查 + 生成 ara_req）
        └─ 受 FSM 控制（state_q）：
             NORMAL_OPERATION ── 正常解码/发射
             WAIT_IDLE         ── 等 Ara 空闲（改 vlmul 后）
             WAIT_IDLE_FLUSH   ── 异常后等 flush 完成
             RESHUFFLE         ── 注入字节重排微操作
        └─ ara_req_o ──> sequencer
```

**两个 dispatcher 特有的机制**：

1. **`eew_q[0..31]` + 字节重排（reshuffle）**：每个向量寄存器记录它当前的"元素有效宽度（EEW）"布局。当一条指令用**不同的 EEW** 重新解释某个寄存器时，dispatcher 会**注入 slide 微操作**把字节布局重排成"连续元素在连续 lane"（`RESHUFFLE` 状态）。这是 Ara 里 EEW 一致性维护的核心，也是 dispatcher 独有的、别的模块没有的机制。

2. **向量 CSR**：`csr_vl_q`/`csr_vtype_q`/`csr_vstart_q`/`csr_vxrm_q`/`csr_vxsat_q`，配套转换函数 `xlen_vtype()`/`vtype_xlen()`/`next_lmul()`/`prev_lmul()`/`prev_prev_ew()`。CSR 指令（vsetvl 等）在这里处理，只写 `vstart/vxrm/vxsat`，`vl/vtype/vlenb` 只读。

## 4. 上下游依赖

- **上游**：`ara`（例化它，接 `acc_req`、lane 的 vxsat/fflags、VSTU 的完成信号）。
- **下游**：`ara_sequencer`（经 `ara_req`/`ara_resp`）。
- **关键 struct**：`ara_req_t`/`ara_resp_t`（**定义在 `ara.sv`**，dispatcher 生成/消费它们）。

## 5. 改造点（P2 加指令解码的核心）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 VME 矩阵指令** | 在 `p_decoder`（第 373 行的巨型 `always_comb`）里加新 opcode/字段的解码分支，把 `vtfmm`/`vtmmu`/`vtmms` 解码成新的 `ara_op_e` 值，填入 `ara_req_o` | 这是 VME 指令"进 Ara"的第一道解码，不改这里 sequencer 收不到矩阵指令 |
| **P2 加 VME 配置/搬运指令** | 同理解码 `msett*`（配置）、`vtmv.v.t`/`vtmv.t.v`、`vtle`/`vtse`、`vtzero` | 这些是 VME 相对 RVV 的全新增量，`ara_op_e` 枚举要扩 |
| **P2 加 mtype CSR** | dispatcher 要**新增维护 `mtype` CSR**（类比 `vtype`），处理 `msetmtype`/`msettm/n/k` 的 CSR 读写 | mtype 是 Zvt 的新架构状态，dispatcher 是 CSR 的家 |
| **P2 加 SFU 指令** | 在 `p_decoder` 加 `vfexp`/`vftanh`/`vferf` 解码（复用普通向量指令流水，只是 op 不同） | SFU 是逐元素指令，解码比 VME 简单 |
| **P1 SPM/DMA** | 不改（SPM/DMA 是访存/MMIO，不经 dispatcher 解码） | — |

## 6. 坑 / 注意事项

- **这是 3803 行的巨型模块，但结构其实就两大块**：① `p_decoder`（第 373 行起，一个约 3400 行的 `always_comb`，解码 + 合法性 + 生成 ara_req）；② FSM + CSR + reshuffle 逻辑。**读的时候别试图逐行读 p_decoder**，先理解"它输出什么 `ara_req` 字段、在什么状态下输出"，再看具体某条指令的解码分支。
- **`ara_req_t`/`ara_resp_t` 定义在 `ara.sv`，不在本模块**：dispatcher 和 sequencer 之间的接口 struct 在 `ara.sv` 里（第 85-174 行），读 dispatcher 时要去 ara.sv 看这个 struct。
- **reshuffle 是 dispatcher 最容易绕晕的部分**：`eew_q[0..31]` 记录每个寄存器的 EEW，指令用不同 EEW 重解释寄存器时，要注入 slide 微操作重排字节布局。这是 Ara "VRF 条带化 + EEW 一致性"的软件面，P2 加 VME 时若 VME 操作数有不同 EEW，要想想 reshuffle 怎么处理。
- **两条响应路径、时序不同**（官方 doc 强调）：**算术指令**只在解码期可能异常 → 1 拍就能回 CVA6；**访存指令**可能在地址翻译/总线上出错 → 要 freeze dispatcher 直到 VLSU 报回异常/无异常，多拍。理解 dispatcher 的握手要分清这两类。
- **`vl=0` 时大多数指令是 NOP**：直接回响应、不发射，避免标量流水线 stall。
- **CSR 只写 `vstart/vxrm/vxsat`**：`vl/vtype/vlenb` 只读，非法写会异常。
- **`state_qq` 是"上一拍状态"**：源码注释说 "useful to know from which state we come from"，读 FSM 跳转时别和 `state_q`（当前状态）搞混。
