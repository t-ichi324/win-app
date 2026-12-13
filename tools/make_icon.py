"""アイコン(photo_importer/icon.ico)を描いて作る。要Pillow。"""

from pathlib import Path

from PIL import Image, ImageDraw

SCALE = 4  # 大きく描いて縮小し、輪郭をなめらかにする
OUTPUT = Path(__file__).resolve().parents[1] / "photo_importer" / "icon.ico"


def draw() -> Image.Image:
    image = Image.new("RGBA", (256 * SCALE, 256 * SCALE), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    box = lambda *v: [x * SCALE for x in v]

    # 背景
    d.rounded_rectangle(box(8, 8, 248, 248), radius=52 * SCALE, fill="#1f6feb")
    # カメラ本体とファインダー部
    d.rounded_rectangle(box(70, 52, 150, 96), radius=12 * SCALE, fill="#ffffff")
    d.rounded_rectangle(box(32, 74, 224, 204), radius=22 * SCALE, fill="#ffffff")
    d.ellipse(box(184, 90, 204, 110), fill="#ffb000")
    # レンズ
    d.ellipse(box(72, 86, 180, 194), fill="#263445")
    d.ellipse(box(88, 102, 164, 178), fill="#3d8bfd")
    d.ellipse(box(101, 113, 121, 133), fill="#d6e8ff")
    # 取り込みを表す下向き矢印のバッジ
    d.ellipse(box(142, 142, 250, 250), fill="#ffffff")
    d.ellipse(box(150, 150, 242, 242), fill="#1a9f4b")
    d.rectangle(box(185, 168, 207, 200), fill="#ffffff")
    d.polygon(box(168, 196, 224, 196, 196, 226), fill="#ffffff")

    return image.resize((256, 256), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    draw().save(OUTPUT, sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
    print(OUTPUT)
