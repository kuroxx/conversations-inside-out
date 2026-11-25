import sqlite3
from pathlib import Path

import pytest

from app.balls.models import Ball, BallStatus, person_key
from app.balls.store import BallStore


async def test_person_count_counts_people_not_balls() -> None:
    store = BallStore(None)
    for ball_id, key in (("conv_1", "a"), ("conv_2", "a"), ("conv_3", "b")):
        await store.save(Ball(id=ball_id, label="Stranger 1", person_key=key))
    assert store.person_count() == 2
    assert [b.id for b in store.for_person("a")] == ["conv_1", "conv_2"]


async def test_store_round_trip(tmp_path: Path) -> None:
    db = tmp_path / "wall.sqlite3"
    store = BallStore(db)
    await store.load()
    ball = Ball(id="conv_1", label="•••• 0142", person_key=person_key("p1", None))
    ball.status = BallStatus.SEALED
    ball.memories = ["Likes rainy days"]
    await store.save(ball)
    await store.close()

    reloaded = BallStore(db)
    await reloaded.load()
    restored = reloaded.get("conv_1")
    assert restored is not None
    assert restored.status is BallStatus.SEALED
    assert restored.memories == ["Likes rainy days"]


def test_public_view_hides_identity() -> None:
    ball = Ball(id="conv_1", label="•••• 0142", person_key="abc", profile_id="mem_profile_1")
    public = ball.public()
    assert "person_key" not in public
    assert "profile_id" not in public
    assert public["label"] == "•••• 0142"


async def test_people_are_one_per_profile_with_their_latest_ball() -> None:
    store = BallStore(None)
    for ball_id, profile in (("conv_1", "p1"), ("conv_2", "p2"), ("conv_3", "p1")):
        await store.save(Ball(id=ball_id, label="Julio", person_key="k", profile_id=profile))
    await store.save(Ball(id="example_1", label="Ana", person_key="e", example=True))

    assert [(latest.id, count) for latest, count in store.people()] == [
        ("conv_3", 2),
        ("conv_2", 1),
    ]


async def test_store_keeps_one_connection_and_closes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def counting_connect(*args, **kwargs) -> sqlite3.Connection:  # noqa: ANN002, ANN003
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", counting_connect)
    store = BallStore(tmp_path / "wall.sqlite3")
    await store.load()
    for i in range(3):
        await store.save(Ball(id=f"conv_{i}", label="Stranger 1", person_key="a"))
    await store.delete(["conv_0"])
    assert len(opened) == 1

    await store.close()
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")
