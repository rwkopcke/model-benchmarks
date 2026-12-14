"""Smoke tests for the installed model-benchmarks package."""

import importlib.metadata
from collections.abc import Callable

import pytest

import model_benchmarks


def test_package_main_is_callable() -> None:
    assert callable(model_benchmarks.main)


def test_main_prints_greeting(capsys: pytest.CaptureFixture[str]) -> None:
    main: Callable[[], object] = model_benchmarks.main
    result = main()
    captured = capsys.readouterr()

    assert result is None
    assert captured.out == "Hello from model-benchmarks!\n"
    assert captured.err == ""


def test_console_script_entry_point_resolves_to_main() -> None:
    entry_points = importlib.metadata.entry_points(group="console_scripts")
    matching = [
        entry_point
        for entry_point in entry_points
        if entry_point.name == "model-benchmarks"
    ]

    assert len(matching) == 1
    entry_point = matching[0]
    assert entry_point.value == "model_benchmarks:main"

    loaded_main: object = entry_point.load()
    assert loaded_main is model_benchmarks.main
