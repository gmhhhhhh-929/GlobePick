"""图片只交给固定解码脚本；使用一次性禁网容器，失败不回退宿主 Pillow。"""
import asyncio
import base64
import json
from pathlib import Path

from app.infrastructure.extension_sandbox import ExtensionSandboxRunner, SandboxConfig, ExtensionSandboxUnavailable
from app.infrastructure.media_store import MediaError

MAX_UPLOAD = 8 * 1024 * 1024
DECODER = b'''import base64,io,json,warnings
from PIL import Image,ImageOps
Image.MAX_IMAGE_PIXELS=16_000_000
warnings.simplefilter("error",Image.DecompressionBombWarning)
try:
 with Image.open("/workspace/package/upload") as src:
  if src.format not in ("PNG","JPEG","WEBP") or getattr(src,"n_frames",1)!=1 or src.width*src.height>16_000_000: raise ValueError()
  src.load()
  img=ImageOps.exif_transpose(src).convert("RGB")
 img.thumbnail((960,960))
 img.info.clear()
 for quality in (85,75,65,50,35):
  out=io.BytesIO()
  img.save(out,format="JPEG",quality=quality)
  if len(out.getvalue())<=80*1024: break
  img.thumbnail((max(1,int(img.width*.8)),max(1,int(img.height*.8))))
 else: raise ValueError()
 print(json.dumps({"data":base64.b64encode(out.getvalue()).decode(),"width":img.width,"height":img.height}))
except Exception:
 print(json.dumps({"error":"invalid_image"}))
'''


class ImageDecoder:
    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = asyncio.Lock()

    async def decode(self, raw: bytes):
        if not raw or len(raw) > MAX_UPLOAD:
            raise MediaError("图片不能超过 8 MB",413)
        if self._lock.locked():
            raise MediaError("图片正在处理中，请稍后重试",429)
        async with self._lock:
            try:
                config = SandboxConfig.load(self.folder / "image-decoder")
                result = await ExtensionSandboxRunner(config).run({"decode.py":DECODER,"upload":raw},"decode.py",{})
            except (ExtensionSandboxUnavailable, OSError):
                raise MediaError("图片隔离处理服务尚未就绪",503) from None
            if result["status"] != "completed" or not result["cleanup_verified"]:
                raise MediaError("图片处理失败或超时，请使用较小的静态图片")
            try:
                decoded = json.loads(result["stdout"])
                data = base64.b64decode(decoded["data"],validate=True)
                width,height = decoded["width"],decoded["height"]
                if not data.startswith(b"\xff\xd8") or len(data)>80*1024 or not 1<=width<=960 or not 1<=height<=960:
                    raise ValueError()
                return data,width,height
            except (ValueError, KeyError, TypeError):
                raise MediaError("仅支持有效的静态 JPG、PNG、WebP 图片，最多 1600 万像素") from None
