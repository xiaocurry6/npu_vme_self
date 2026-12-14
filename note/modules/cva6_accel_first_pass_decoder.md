# cva6_accel_first_pass_decoder

- **文件路径**：`hardware/src/cva6_accel_first_pass_decoder.sv`（165 行）
- **依赖层**：Level 1（`Bender.yml`）
- **官方文档**：无（小模块，源码即文档）

## 1. 职责（一句话）

**CVA6 侧的"第一道关卡"**：纯组合逻辑，判断一条指令是不是向量指令（`is_accel_o`），并产生一条**预解码的 scoreboard 条目**（`instruction_o`，标记 `fu=ACCEL`），把指令从 CVA6 的 issue 阶段路由到加速器接口（cvxif → Ara）。是"向量指令从 CVA6 到 Ara"的入口。

## 2. 端口 / 配置参数

**关键参数**：`CVA6Cfg`（CVA6 配置）、`scoreboard_entry_t`（CVA6 记分板条目类型）。

**关键端口**：

| 端口 | 方向 | 含义 |
|---|---|---|
| `instruction_i[31:0]` | in | 来自取指（IF）的指令 |
| `fs_i` / `vs_i` | in | 浮点扩展状态 / **向量扩展状态**（`riscv::xs_t`） |
| `is_accel_o` | out | 是不是向量指令（决定要不要发加速器） |
| `instruction_o` | out | 预解码指令（`scoreboard_entry_t`，`fu=ACCEL`） |
| `illegal_instr_o` | out | 是否非法指令 |
| `is_control_flow_instr_o` | out | 是否控制流指令（**恒 0**，向量指令不改控制流） |

## 3. 数据通路 vs 控制通路

**纯组合逻辑，无状态、无数据通路**。两条 `always_comb`：

**第一块**（按 opcode 判断 `is_accel` + 读哪些标量寄存器）：

| opcode | 判断依据 | 读哪些标量寄存器 |
|---|---|---|
| `OpcodeVec`（向量算术） | funct3（OPFVV/OPMVV/OPIVX/OPFVF/OPMVX/OPCFG） | 依 funct3 而定：`OPIVX`/`OPMVX` 读 rs1、`OPFVF` 读 fs1、`OPCFG` 读 rs1/rs2/rd（vsetvl 系列）… |
| `OpcodeLoadFp`/`StoreFp`（向量访存） | `{mew, width}` 匹配 VLxE/VSxE 编码 | 读 rs1；strided（`mop==2'b10`）时还读 rs2 |
| `OpcodeAmo`（向量原子 VAMO） | width 匹配 | 读 rs1 |
| `OpcodeSystem`（CSR） | funct3 是 CSR 指令 + `is_vector_csr()` | 读 rs1/rs2/rd（向量 CSR） |

**第二块**（生成 scoreboard 条目 + 判非法）：

```
if (is_accel && vs_i != Off):
  instruction_o.fu     = ACCEL
  instruction_o.vfp    = is_vfp
  instruction_o.rs1/rs2/rd = 标量寄存器号
  instruction_o.op     = ACCEL_OP_STORE/LOAD/FS1/FD/OP   ← 由 {is_store,is_load,is_fs1,is_fs2,is_fd} 编码
  instruction_o.result = {符号扩展, instruction_i[31:0]}   ← 把原始指令塞进 result 字段
  illegal_instr_o      = (is_vfp && fs_i == Off)          ← 浮点向量指令但浮点关 = 非法
```

## 4. 上下游依赖

- **上游**：CVA6 的 issue 阶段（`instruction_i` 来自 IF）。
- **下游**：CVA6 的记分板/发射逻辑（`instruction_o` 被 CVA6 用于发射到加速器接口）。
- **关键 struct**：`scoreboard_entry_t`（CVA6 记分板条目）、`rvv_instruction_t`（RVV 指令位域视图）、`riscv::instruction_t`（标量指令位域视图）。

## 5. 改造点（P2 加指令的入口关卡）

| 目标 | 具体动哪 | 备注 |
|---|---|---|
| **P2 加 VME 矩阵指令** | 第一个 `case(opcode)` 加新分支：Zvt 的矩阵算术（`vtfmm`/`vtmmu`/`vtmms`，OP-VE opcode `1110111`）和配置指令（`msett*`，OP-V `1010111` 的 funct3=111）要被识别为 `is_accel=1`，并正确标记读哪些标量寄存器（矩阵指令读 vs1/vs2 对应的向量寄存器，标量寄存器是 mtd/tile 号） | 这是"新指令进 Ara"的第一道门，不在这里加识别，指令根本到不了 dispatcher |
| **P2 加 SFU 指令** | 同理：`vfexp`/`vftanh`/`vferf` 若是自定义向量指令（复用 OPFVV 之类），要在这里被识别为向量指令 + 标量寄存器标记正确 | SFU 指令走普通向量流水，识别逻辑通常能复用现有 OpcodeVec 分支 |
| **P1 SPM/DMA** | 不改（SPM/DMA 是访存/MMIO，不经过这里的指令识别） | — |

## 6. 坑 / 注意事项

- **这是 CVA6 侧的模块，不在 Ara 内部**：虽然源码在 `ara/hardware/src/` 下，但它是被 CVA6 的 issue 阶段例化的（`import ariane_pkg::*`），作用是"把向量指令从 CVA6 分流到加速器口"。读 Ara 时别把它当成 Ara 的 dispatcher。
- **`is_control_flow_instr_o` 恒为 0**：向量指令从不改控制流（注释明说），所以这个输出永远接 0。
- **`vs_i`（向量扩展状态）是关键门控**：只有 `vs_i != Off`（向量扩展已开启）时才真正发加速器，否则向量指令非法。P2 加指令时若依赖新的 CSR/状态，可能也要加类似的"扩展开关"判断。
- **`ACCEL_OP_*` 编码很紧凑**：用 `{is_store, is_load, is_fs1, is_fs2, is_fd}` 五位的 one-hot 选 op 类型，读代码时看到这五行 `case` 别以为是重复，是五种操作数组合。
- **标量寄存器的"读"标记很重要**：这里标记的 rs1/rs2/rd 决定 CVA6 记分板会不会为这条向量指令等标量寄存器——标错会导致标量数据冒险漏判（比如矩阵指令的 mtd/tile 号标量寄存器）。
- **VME 指令的 opcode 空间是新占的**：Zvt 用 OP-VE（`1110111`）这类新 opcode，现有 `case(opcode)` 里没有对应分支，所以**必须显式加**，不能指望复用 `OpcodeVec`。
