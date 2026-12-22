# PQR 趋势图字体

`NotoSerifSC-Regular.ttf`、`NotoSerifSC-Bold.ttf` 由
`backend/assets/fonts/NotoSerifSC.ttf`（Noto Serif SC 可变字体，wght 200–900）
用 fontTools 的 `varLib.instancer` 分别固定 wght=400/700 生成。

matplotlib 不解析可变字体的字重轴，只会把可变字体按默认的 ExtraLight(200)
注册，因此趋势图要用这里导出的静态 Regular/Bold 实例才能让标题的 bold 生效。
原可变字体仍留给 COA 转 PDF 的 fontconfig 使用。

在 `backend/` 目录下重新生成（和现有文件的生成方式一致）：

```python
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

for weight, style in ((400, "Regular"), (700, "Bold")):
    font = TTFont("assets/fonts/NotoSerifSC.ttf")
    instance = instantiateVariableFont(font, {"wght": weight}, updateFontNames=True)
    instance.save(f"assets/qa/apr/fonts/NotoSerifSC-{style}.ttf")
```
