import re

with open('app/static/js/pipeline.js') as f:
    js = f.read()
with open('app/templates/pipeline/index.html') as f:
    html = f.read()

js_ids = set(re.findall(r"\$\('([^']+)'\)", js))
html_ids = set(re.findall(r'id="([^"]+)"', html))

missing = js_ids - html_ids
print('IDs in JS missing from HTML:')
for x in sorted(missing):
    print(' ', x)
