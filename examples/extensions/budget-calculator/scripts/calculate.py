"""此脚本只在隔离容器执行；输入文件由平台提供。"""
import json
from decimal import Decimal
from pathlib import Path
import sys

request = json.loads(Path(sys.argv[1]).read_text())
total = sum((Decimal(str(p)) for p in request["prices"]), Decimal(0)) + Decimal(str(request.get("shipping", 0)))
remaining = Decimal(str(request["budget"])) - total
print(json.dumps({"total": float(total.quantize(Decimal("0.01"))), "remaining": float(remaining.quantize(Decimal("0.01")))}))
