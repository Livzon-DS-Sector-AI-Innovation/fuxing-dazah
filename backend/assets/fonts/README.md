# 随代码打包的中文字体

服务器镜像里没有中文字体，HR 出 PDF、COA 转 PDF、PQR 趋势图都用这个目录。

| 文件 | 用途 |
| --- | --- |
| `NotoSansSC.ttf` | 黑体类回退（HR 离职证明/offer、COA 转 PDF 的 fontconfig）。可变字体 |
| `NotoSerifSC-Regular.ttf`、`NotoSerifSC-Bold.ttf` | 宋体类回退（COA 转 PDF 的 fontconfig、PQR 趋势图）。静态字重 400 / 700 |

思源宋体只保留静态 Regular/Bold 这一份，不保留可变版：matplotlib 不解析可变
字体的字重轴，可变字体只会按默认的 ExtraLight(200) 注册，趋势图的
`fontweight="bold"` 对中文会静默失效。

重新生成（在 `backend/` 目录下；可变字体原文件从 Google Fonts 的 Noto Serif SC
下载，仓库里不保留）：

```python
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

for weight, style in ((400, "Regular"), (700, "Bold")):
    font = TTFont("下载得到的思源宋体可变字体.ttf")
    instance = instantiateVariableFont(font, {"wght": weight}, updateFontNames=True)
    instance.save(f"assets/fonts/NotoSerifSC-{style}.ttf")
```
