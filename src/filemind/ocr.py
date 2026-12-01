"""Recognize document images with the models shipped in the RapidOCR wheel."""

from contextlib import closing
from functools import cache
from io import BytesIO
from math import isfinite
from pathlib import Path
from time import monotonic

from PIL import Image, ImageOps

_IMAGE_FORMATS = ("PNG", "JPEG", "WEBP", "BMP")
_MAX_IMAGE_PIXELS = 24_000_000
_RENDER_SIDE = 2_000


class OcrError(ValueError):
    """OCR could not process the input."""


@cache
def _engine():
    try:
        import rapidocr

        models = Path(rapidocr.__file__).parent / "models"
        params = {
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        # Explicit bundled paths keep the worker off RapidOCR's model-download path.
        for stage, name in (
            ("Det", "PP-OCRv6_det_small.onnx"),
            ("Cls", "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
            ("Rec", "PP-OCRv6_rec_small.onnx"),
        ):
            path = models / name
            if not path.is_file():
                raise OcrError("本地 OCR 模型缺失，请重新同步项目依赖。")
            params[f"{stage}.model_path"] = str(path)
        return rapidocr.RapidOCR(params=params)
    except OcrError:
        raise
    except Exception as error:
        raise OcrError("无法加载本地 OCR，请检查项目依赖。") from error


def recognize_image(image: Image.Image) -> str:
    try:
        result = _engine()(image)
    except OcrError:
        raise
    except Exception as error:
        raise OcrError("本地 OCR 识别失败。") from error
    return "\n".join(line.strip() for line in (result.txts or ()) if line.strip())


def decode_image(data: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(data), formats=_IMAGE_FORMATS) as source:
            if source.width * source.height > _MAX_IMAGE_PIXELS:
                raise OcrError("图片超过 2400 万像素的 OCR 上限。")
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.thumbnail((_RENDER_SIDE, _RENDER_SIDE), Image.Resampling.LANCZOS)
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
    except OcrError:
        raise
    except Image.DecompressionBombError as error:
        raise OcrError("图片超过 2400 万像素的 OCR 上限。") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise OcrError("无法解码图片。请检查格式及完整性。") from error
    return background


def pdf_text(data: bytes, pages: list[int], deadline: float) -> tuple[dict[int, str], str]:
    from pypdfium2 import PdfDocument, PdfiumError

    recognized = {}
    completed = 0
    reason = ""
    try:
        with PdfDocument(data) as document:
            for number in pages:
                if monotonic() >= deadline:
                    reason = "已达到单文件 OCR 时间上限。"
                    break
                try:
                    with closing(document[number - 1]) as page:
                        width, height = page.get_size()
                        if not (isfinite(width) and isfinite(height) and min(width, height) > 0):
                            continue
                        scale = min(3.0, _RENDER_SIDE / max(width, height))
                        with closing(page.render(scale=scale)) as bitmap:
                            text = recognize_image(bitmap.to_pil())
                except PdfiumError:
                    continue
                if text:
                    recognized[number] = text
                completed += 1
    except PdfiumError:
        reason = "无法渲染扫描页。"
    except OcrError as error:
        reason = str(error)

    if completed < len(pages):
        reason = f"有 {len(pages) - completed} 页未完成 OCR。{reason}"
    return recognized, reason
