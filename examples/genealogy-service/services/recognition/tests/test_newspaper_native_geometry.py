import pytest
from genealogy_ocr import adapters
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import digest_file
from genealogy_ocr.newspaper_columns import recognize_columns
from PIL import Image, ImageDraw

HEADING = "ИЗБРАННЫЕ ДЕПУТАТЫ"
LEFT = (
    "Первый сельсовет",
    "Иван Иванович Иванов",
    "Пётр Петрович Петров",
    "Анна Сергеевна Волкова",
    "Мария Ивановна Никитина",
)
RIGHT = (
    "Второй сельсовет",
    "Николай Николаевич Соколин",
    "Степан Егорович Фёдоров",
    "Василий Семёнович Орлов",
    "Андрей Петрович Алексеев",
)
OTHER_PAGE = "Егор Павлович Корнев"


@pytest.mark.parametrize(
    "engine, recover_with_crops", [("tesseract", False), ("rapidocr", False), ("rapidocr", True)]
)
def test_reading_order_from_native_geometry_and_review_of_detached_strip(
    engine, recover_with_crops, tmp_path, monkeypatch
):
    layout, fragments = [], []

    def row(parts):
        bounds = [bounds for _, bounds in parts]
        text = " ".join(text for text, _ in parts)
        box = [bounds[0][0], bounds[0][1], bounds[-1][2], bounds[-1][3]]
        layout.append({"kind": "line", "text": text, "bbox": box})
        if engine == "rapidocr":
            left, top, right, bottom = box
            fragments.append(
                {
                    "text": text,
                    "polygon": [[left, top], [right, top], [right, bottom], [left, bottom]],
                }
            )
        else:
            for value, (left, top, right, bottom) in parts:
                words = value.split()
                step = (right - left) // len(words)
                for i, word in enumerate(words):
                    fragments.append(
                        {
                            "text": word,
                            "bbox": [
                                left + i * step,
                                top,
                                right if i == len(words) - 1 else left + (i + 1) * step - 3,
                                bottom,
                            ],
                        }
                    )

    row([(HEADING, [30, 8, 460, 28])])
    for i, (left, right) in enumerate(zip(LEFT, RIGHT, strict=True)):
        y = 44 + 19 * i
        parts = [(left, [24, y, 208, y + 12]), (right, [263, y, 468, y + 12])]
        if i == 2:
            row(parts)
        else:
            for part in parts:
                row([part])
        if i == 1:
            row([(OTHER_PAGE, [596, y, 639, y + 12])])
    payload = {
        "text": "\n".join(line["text"] for line in layout),
        "fragments": fragments,
        "text_layout": layout if engine == "tesseract" else [],
        "device": "cpu",
    }

    path = tmp_path / "page.png"
    original = Image.new("RGB", (640, 170), "white")
    draw = ImageDraw.Draw(original)
    draw.rectangle((24, 82, 207, 93), fill=(1, 0, 0))
    draw.rectangle((263, 82, 467, 93), fill=(2, 0, 0))
    original.save(path)
    monkeypatch.setattr(adapters, "weight_inventory", lambda config, root: (root, {}))

    def recognize(_config, image, _weights, _work):
        with Image.open(image) as raster:
            if raster.height == 24 and recover_with_crops:
                for code, text in enumerate((LEFT[2], RIGHT[2]), 1):
                    mask = raster.getchannel("R").point(
                        [255 if i == code else 0 for i in range(256)]
                    )
                    if box := mask.getbbox():
                        return {
                            "text": text,
                            "fragments": [{"text": text, "bbox": box}],
                            "device": "cpu",
                        }
            if raster.width != 640:
                return {"text": "", "fragments": [], "device": "cpu"}
        return payload

    monkeypatch.setattr(
        adapters, "tesseract" if engine == "tesseract" else "python_backend", recognize
    )
    request = PageRequest(
        processing_id="columns",
        source_ids={"source_id": "archive", "document_id": "doc", "page_id": "page"},
        image_id="scan",
        image={"path": path.name, "width": 640, "height": 170, "sha256": digest_file(path)},
        document_type="newspaper",
        page_number=1,
        model="print",
        source={"description": "Synthetic columns and detached page strip"},
    )
    outcome = OCRService(
        tmp_path, tmp_path, {"print": Profile(adapter={"engine": engine, "weights": engine})}
    ).recognize_page(request)
    page = outcome.to_ocr_page_result(image_ref="/image")
    assert page.status == "completed" and page.image_ref == "/image"
    lines = [fragment for fragment in page.fragments if fragment.kind == "line"]
    assert lines[0].role == "heading_candidate"
    assert lines[-1].review_status == "review_required" and lines[-1].text == OTHER_PAGE
    assert lines[-1].bbox == (596, 63, 639, 75)
    if engine == "tesseract" or recover_with_crops:
        assert [line.text for line in lines] == [HEADING, *LEFT, *RIGHT, OTHER_PAGE]
        assert lines[3].bbox == (24, 82, 208, 94)
        assert lines[8].bbox == (263, 82, 468, 94)
    if engine == "tesseract":
        words = [
            fragment for fragment in page.fragments if fragment.parent_id == lines[3].fragment_id
        ]
        assert [word.text for word in words] == LEFT[2].split()
    if engine == "rapidocr" and not recover_with_crops:
        assert [line.text for line in lines] == [
            HEADING,
            *LEFT[:2],
            *LEFT[3:],
            *RIGHT[:2],
            *RIGHT[3:],
            LEFT[2] + " " + RIGHT[2],
            OTHER_PAGE,
        ]
        assert lines[-2].review_status == "review_required"
        assert lines[-2].role is None and lines[-2].bbox == (24, 82, 468, 94)
    assert "\n".join(line.text for line in lines) == "\n".join(
        line for line in page.recognized_text.splitlines() if line
    )
    config = outcome.attempts[-1].result.configuration
    assert config["newspaper_native"] == {
        key: payload[key] for key in ("text", "fragments", "text_layout")
    }
    assert config["newspaper_areas"][-1]["review_reason"] == "possible_adjacent_page"


def test_without_native_coordinates_keeps_native_text_and_order():
    payload = {
        "text": "Первая строка\nВторая строка",
        "fragments": [
            {"text": "Первая строка", "bbox": [10, 10, 80, 20]},
            {"text": "Вторая строка"},
        ],
    }
    image = Image.new("RGB", (100, 100))

    def unexpected_crop(_):
        pytest.fail("A crop needs reliable geometry")

    assert recognize_columns(payload, image, "rapidocr", unexpected_crop) is payload
