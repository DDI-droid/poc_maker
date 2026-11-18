"""Quick check that every configured role answers, returns JSON and (for vision) reads an image."""

import asyncio
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pocmaker.llm import LLM, image_part  # noqa: E402


async def main() -> None:
    llm = LLM()
    print("health:", await llm.health())
    t = time.time()
    out = await llm.complete_json("orchestrator", "Return {\"ok\": true, \"n\": <number of letters in 'poc'>}.", "go")
    print(f"json ({time.time() - t:.1f}s):", out)
    img = Path("/tmp/pocmaker_smoke.png")
    im = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(im).text((20, 50), "LOGIN  |  Dashboard  |  Reports", fill="black")
    im.save(img)
    t = time.time()
    res = await llm.chat("vision", [{"role": "user", "content": [{"type": "text", "text": "Transcribe the text in this image."}, image_part(img)]}], max_tokens=200)
    print(f"vision ({time.time() - t:.1f}s):", res.content[:200])
    await llm.aclose()


asyncio.run(main())
