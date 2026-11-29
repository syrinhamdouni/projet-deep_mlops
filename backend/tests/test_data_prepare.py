import csv
import shutil
from pathlib import Path

import pytest
from PIL import Image

from src.data.prepare import (
    build_manifests,
    collect_images,
    image_hash,
)


def create_test_images(
    directory: Path,
    count: int = 6,
    color_offset: int = 0,
) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = []

    for index in range(count):
        path = directory / f"image_{index}.png"
        image = Image.new(
            "RGB",
            (32, 32),
            color=(
                index * 30 + color_offset,
                index * 20 + color_offset,
                index * 10 + color_offset,
            ),
        )
        image.save(path)
        paths.append(path)

    return paths


def test_image_hash_is_stable(tmp_path):
    image_path = tmp_path / "sample.png"
    Image.new("RGB", (32, 32), color="red").save(image_path)

    first_hash = image_hash(image_path)
    second_hash = image_hash(image_path)

    assert first_hash == second_hash
    assert len(first_hash) == 64


def test_collect_images_removes_duplicates_and_skips_invalid(tmp_path):
    raw_dir = tmp_path / "raw"
    class_dir = raw_dir / "healthy"
    paths = create_test_images(class_dir)

    shutil.copy2(paths[0], class_dir / "duplicate.png")
    (class_dir / "invalid.jpg").write_text("not an image")

    classes = collect_images(raw_dir)

    assert "healthy" in classes
    assert len(classes["healthy"]) == 6
    assert sum(len(group) for group in classes["healthy"]) == 7
    assert sum(len(group) > 1 for group in classes["healthy"]) == 1


def test_collect_images_rejects_conflicting_classes(tmp_path):
    raw_dir = tmp_path / "raw"
    first_class = raw_dir / "healthy"
    second_class = raw_dir / "diseased"

    paths = create_test_images(first_class, count=1)
    second_class.mkdir(parents=True)
    shutil.copy2(paths[0], second_class / "same_image.png")

    with pytest.raises(ValueError, match="different classes"):
        collect_images(raw_dir)


def test_build_manifests_is_reproducible_and_disjoint(tmp_path):
    raw_dir = tmp_path / "raw"
    create_test_images(raw_dir / "healthy")
    create_test_images(raw_dir / "diseased", color_offset=100)

    output_one = tmp_path / "output_one"
    output_two = tmp_path / "output_two"

    counts_one = build_manifests(raw_dir, output_one, seed=42)
    counts_two = build_manifests(raw_dir, output_two, seed=42)

    assert counts_one == counts_two

    for split in ("train", "val", "test"):
        first = (output_one / f"{split}.csv").read_text(encoding="utf-8")
        second = (output_two / f"{split}.csv").read_text(encoding="utf-8")
        assert first == second

    rows = {}
    for split in ("train", "val", "test"):
        with (output_one / f"{split}.csv").open(
            newline="", encoding="utf-8"
        ) as file:
            rows[split] = list(csv.DictReader(file))

    paths_by_split = {
        split: {row["path"] for row in split_rows}
        for split, split_rows in rows.items()
    }

    assert paths_by_split["train"].isdisjoint(paths_by_split["val"])
    assert paths_by_split["train"].isdisjoint(paths_by_split["test"])
    assert paths_by_split["val"].isdisjoint(paths_by_split["test"])

    assert counts_one == {"train": 8, "val": 2, "test": 2}


@pytest.mark.parametrize(
    "validation_size,test_size",
    [
        (-0.1, 0.15),
        (0.15, -0.1),
        (0.5, 0.5),
    ],
)
def test_build_manifests_rejects_invalid_split_sizes(
    tmp_path, validation_size, test_size
):
    with pytest.raises(ValueError):
        build_manifests(
            tmp_path / "unused_raw",
            tmp_path / "unused_output",
            validation_size=validation_size,
            test_size=test_size,
        )

