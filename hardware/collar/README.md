# 翻领外壳

[下载 STEP 装配](https://github.com/yangwinnietang/fashionos-yijian/releases/download/v0.1.0/Yijian_Collar.step)。三份 STL 由同一套几何生成，并已按打印方向摆放。

| 文件 | 部件 |
| --- | --- |
| [01_Base.stl](print/01_Base.stl) | 底座 |
| [02_Collar.stl](https://github.com/yangwinnietang/fashionos-yijian/releases/download/v0.1.0/02_Collar.stl) | 翻领外壳 |
| [03_Turntable.stl](print/03_Turntable.stl) | 转台 |

设计采用毫米尺寸。切片前按实际板卡、线材、紧固件和打印机核对安装与公差。

## 重新生成

建模脚本使用 Python 与 OCP bindings。安装 `cadquery-ocp` 后，在本目录运行下列命令。模型和中间文件分别写入 `output/` 与 `build/`。

```bash
python -m pip install cadquery-ocp
python build_collar.py --output output --work build
```
