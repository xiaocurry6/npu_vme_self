# Zvt（Vector Matrix Extensions）规范阅读笔记

> 来源：RISC-V 指令集手册 · Chapter 12 Matrix Extensions · 12.1 Zvt Family of Vector Matrix Extensions, Version 0.4
> 说明：Zvt 即你说的“VME”（Vector Matrix Extensions），指令前缀为 `Zvt`。本文为个人阅读笔记，只记要点。

---

## 1. 定位与核心思想

- **定位**：在向量扩展（V）之上叠加矩阵能力。输入（A、B）复用**向量寄存器**，累加结果（C）存放在新增的专用 **矩阵 tile** 状态里。
- **设计哲学**：不重造向量单元；矩阵单元是向量单元的“延伸部件”。

---

## 2. 架构语义

### 2.1 运算模型

```
C[tm,tn] += A[tk,tm]ᵀ × B[tk,tn]
```

- C：累加器，存放在 **matrix tile**；A、B：来自**向量寄存器组**。
- 本质是**外积**（outer product）累加，适合脉动阵列/张量核心。

### 2.2 核心状态：矩阵 tile

| 概念 | 含义 |
|---|---|
| **tile** | 可单独寻址的二维**方形**矩阵，独立于向量寄存器的累加器状态 |
| **TE** | tile 边长（@TEW=32 的元素个数）；2 的幂；`4 ≤ TE ≤ VLEN/4`（上界：一行须装进 8 寄存器） |
| **ETE** | 有效边长：`ETE = TEW<64 ? TE : TE/2`；tile = ETE×ETE |
| **punning** | 同一块物理存储按 TEW 重解释：TEW=8/16/32/64 → 16/8/4/8 块 tile |
| 命名 | 按 16 槽位编号 mt0..mt15，宽 TEW 时忽略低位（mt0/mt4/mt8/mt12…） |

**TEW=32 时固定 4 块 tile：mt0、mt4、mt8、mt12。**

### 2.3 关键参数关系

| 参数 | 含义 | 谁定 |
|---|---|---|
| VLEN | 一根向量寄存器宽度（bit） | 硬件固定 |
| TE | tile 边长（元素@32bit） | 硬件固定 |
| SEW | 输入元素宽度 | 运行时（vtype.vsew） |
| TEW | 累加器宽度 = `SEW × TWIDEN` | 推导 |
| TWIDEN | 加宽因子 ∈ {1,2,4} | mtype.mtwiden |
| tm/tn/tk | M/N/K 三维度 | mtype + vl |
| LMUL | 一行占几根寄存器 | 推导 |

**核心公式链：**

```
EVE    = VLEN / SEW                       # 一根寄存器装几个元素
TWIDEN = 1 << (mtwiden - 1)               # mtwiden∈{1,2,3}→{1,2,4}，0=未配置
TEW    = SEW × TWIDEN
ETE    = TEW < 64 ? TE : TE/2
LMUL   = 2^vlmul, vlmul = log2(min(8/KMAX, 8/TWIDEN, ceil(ETE/EVE)))
KMAX   = 32 / SEW                         # SEW=8/16/32 → 4/2/1
预算    = K × LMUL ≤ 8                     # 整个操作数 ≤ 8 寄存器
tn      = min(vl, ETE)
```

**数据布局**：操作数 A/B = tk 行，每行一个向量寄存器组（LMUL），行间距固定 `8/KMAX`（与 LMUL 解耦 → LMUL-agnostic 软件）。基址寄存器须被 LMUL 整除；基址 `mod 8 < 8/KMAX`。

### 2.4 CSR

**mtype（地址 0xC23，非特权只读）**

| 位 | 字段 | 值域 |
|---|---|---|
| XLEN-1:24 | reserved | — |
| 23:10 | **tm[13:0]** | 0~TE |
| 9:8 | reserved | — |
| 7:5 | **tk[2:0]** | 0~4 |
| 4:2 | reserved | — |
| 1:0 | **mtwiden[1:0]** | 0=未配置 |

- `tn` 不在 mtype 里，由 **vl** 推导：`tn = min(vl, ETE)`。
- 上下文：mtype 属向量上下文；**mstatus[30:29]** 新增 MS 字段（类比 FS），控制 tile 状态访问。

### 2.5 扩展家族

| 类别 | 扩展 |
|---|---|
| 搬运（按 TEW） | Zvtbase（TEW=32）、Zvt8e、Zvt16e、Zvt64e |
| 计算（按类型） | Zvti8i32mm、Zvtofp8fmm、Zvtfp16fmm、Zvtbf16fmm、Zvtfmm、Zvtdmm |
| TE 声明 | ZvtNt（表示 TE=N，如 Zvt32t） |

---

## 3. 指令集

### 3.1 配置指令（OP-V = 1010111，funct3=111）

| 指令 | 功能 |
|---|---|
| `msettn rd, rs1` | tn=vl=`min(rs1, LMUL*EVE, ETE)`；未配置时退化 vsetvl |
| `msettm rd, rs1` | tm=`min(rs1, LMUL*EVE, ETE)` |
| `msettk rd, rs1` | tk=`min(rs1, KMAX)` |
| `msetmtype rs1, rs2` | mtype=rs1, vtype=rs2 |
| `msetmtypei imm` | mtype.mtwiden / vtype.vsew / altfmt 来自立即数 |

**行为**：`vl=0`；`vma=vta=1`；`vill |= (SEW*TWIDEN>ELEN)`；`tk=min(tk,KMAX)`；`tm=min(tm,LMUL*EVE,ETE)`；推导 LMUL、TEW、ETE。rs1/rs2/rd 均为**标量寄存器**；mtwiden=0 时未配置。

### 3.2 数据搬运指令

**tile ↔ 内存**（EEW 静态编码在指令里，无 mask，强制自然对齐，长度 `min(vl,ETE)`，连续升序）

| 指令 | 功能 | opcode |
|---|---|---|
| `vtle8/16/32/64 rs2, (rs1)` | 内存→tile（rs1=地址，rs2=TSS） | 0000111 (LOAD-FP) |
| `vtse8/16/32/64 rs2, (rs1)` | tile→内存 | 0100111 (STORE-FP) |

**tile ↔ 向量寄存器**（宽度 = SEW 动态；长度 `min(vl,ETE)`）

| 指令 | 功能 | 编码 |
|---|---|---|
| `vtmv.v.t vd, rs1` | tile→向量（rs1=TSS） | OP-V, funct6=010000, funct3=110 |
| `vtmv.t.v rs1, vs2` | 向量→tile | OP-V, funct6=010111, funct3=110 |

**TSS（tile 子集说明符，标量值，放 rs1/rs2）**

| 位 | 字段 |
|---|---|
| 30:27 | tile specifier（0-15） |
| 26:24 | pattern（0=行，1=列） |
| 23:0 | index（行/列号，≥ETE 保留） |

- tile specifier 忽略 `log2(16/NTiles)` 个 LSB（保证指向合法 tile）。
- pattern 行/列可切换 → tile 兼作**转置缓冲**。

### 3.3 矩阵算术指令（OP-VE = 1110111，funct6=111100）

语义：`mtd += vs2ᵀ × vs1`（vs2=A，vs1=B，mtd=C；rd 字段编码 tile 号）

| 指令 | funct3 | rd[0] |
|---|---|---|
| `vtfmm.tvv` | 001 | 0 |
| `vtfmm.alt.tvv` | 001 | 1 |
| `vtmmu.tvv` | 000 | 0 |
| `vtmms.tvv` | 000 | 1 |

**数据类型由四个量组合推导**（省 opcode 空间）：

```
vs2(A) 类型 ← opcode + SEW
vs1(B) 类型 ← altfmt + SEW
mtd(C) 类型 ← opcode + SEW + TWIDEN
```

| 指令 | SEW | TWIDEN | altfmt | A(vs2) | B(vs1) | C(mtd) | 扩展 |
|---|---|---|---|---|---|---|---|
| vtfmm | 8 | 4 | 0 | E4M3 | E4M3 | FP32 | Zvtofp8fmm |
| vtfmm | 8 | 4 | 1 | E4M3 | E5M2 | FP32 | Zvtofp8fmm |
| vtfmm.alt | 8 | 4 | 0 | E5M2 | E4M3 | FP32 | Zvtofp8fmm |
| vtfmm.alt | 8 | 4 | 1 | E5M2 | E5M2 | FP32 | Zvtofp8fmm |
| vtfmm | 16 | 2 | 0 | FP16 | FP16 | FP32 | Zvtfp16fmm |
| vtfmm.alt | 16 | 2 | 1 | BF16 | BF16 | FP32 | Zvtbf16fmm |
| vtfmm | 32 | 1 | 0 | FP32 | FP32 | FP32 | Zvtfmm |
| vtfmm | 64 | 1 | 0 | FP64 | FP64 | FP64 | Zvtdmm |
| vtmmu | 8 | 4 | 0 | uint8 | uint8 | int32 | Zvti8i32mm |
| vtmmu | 8 | 4 | 1 | uint8 | int8 | int32 | Zvti8i32mm |
| vtmms | 8 | 4 | 0 | int8 | uint8 | int32 | Zvti8i32mm |
| vtmms | 8 | 4 | 1 | int8 | int8 | int32 | Zvti8i32mm |

**执行语义**：
- 形状由 tm/tn/tk 决定；任一为 0 → 不计算、不更新状态。
- `[0,tm-1]×[0,tn-1]` 外为 tail（tail-agnostic）。
- FP 异常标志只更新 **NV、OF**（不更新 NX/UF/DZ）。
- 累加算术：
  - **SEW ≤ 16**：定点批量累加 → 转 FP32 用 **RVBNA 舍入到奇** → IEEE754 累加；
  - **SEW ≥ 32**：IEEE754 算乘积 → 按 `frm` 舍入到 TEW 位 → IEEE754 累加。
  - **先舍入乘积再加**（本版不做 FMA）。
- `vstart ≠ 0` → illegal-instruction（算术不可断点恢复）。
- FP8 原生只支持 OCP MX（E4M3/E5M2）。

### 3.4 清零指令

| 指令 | 功能 | 编码 |
|---|---|---|
| `vtzero mtd` | 目标 tile 的 tm×tn 子矩阵写 0（累加前初始化） | OP-V, funct6=010000, funct3=110, vs2=11110, vs1=00000 |

- 支持 TEW=8（故 tile 号编满 4 位：`rd[4:1]=t[3:0]`）；tail-agnostic；属 Zvtbase。

---

## 4. 速查：关键约束

| 约束 | 内容 |
|---|---|
| tile 上界 | `TE ≤ VLEN/4`（TEW=32 一行 ≤ 8 寄存器） |
| 8 寄存器预算 | `K × LMUL ≤ 8` |
| 内维上限 | `KMAX = 32/SEW`（≤4） |
| 行间距 | 固定 `8/KMAX`，与 LMUL 无关 |
| tile 号合法 | `t mod (16/NTiles) == 0`，否则 reserved |
| 未配置 | mtwiden=0 时，算术/搬运/tile 访问相关指令 reserved |

## 5. 数据通路总览

```
内存 ←→ 向量寄存器    （vle / vse，已有）
内存 ←→ tile          （vtle / vtse）
向量寄存器 ←→ tile     （vtmv.v.t / vtmv.t.v）
tile 清零              （vtzero）
计算                   （vtfmm / vtmmu / vtmms：mtd += vs2ᵀ·vs1）
```

典型流程：配置（msetmtype[i] + msettm/n/k）→ vtzero 清 C → 输入 vle 装向量 → 矩阵乘累加到 tile → vtmv.v.t 取回向量 → 向量后处理 → vse 存出。
