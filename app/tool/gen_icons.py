"""Copies the icon drawings of the web app into lib/ui/icon_paths.dart. Run from app/: python3 tool/gen_icons.py"""
import re

js = open("../web/assets/js/util.js", encoding="utf-8").read()
block = js[js.index("const P = {"):js.index("};\nexport function icon")]
icons = re.findall(r"^\s+(\w+): '(.*)',?$", block, re.M)
out = "/// Made by tool/gen_icons.py from the web app's icons. Do not edit.\nlibrary;\n\nconst iconPaths = <String, String>{\n"
out += "".join(f"  '{name}':\n      '{path}',\n" for name, path in icons) + "};\n"
open("lib/ui/icon_paths.dart", "w", encoding="utf-8").write(out)
print(len(icons), "icons")
