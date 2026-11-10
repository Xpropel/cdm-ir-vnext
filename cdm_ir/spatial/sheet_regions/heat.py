"""Paper-mm heat grid. Stdlib only — the compiler does not take numpy."""

from __future__ import annotations

import math
from typing import Sequence


class HeatGrid:
    def __init__(self, width_mm: float, height_mm: float, cell: float = 8.0) -> None:
        self.cell = float(cell)
        self.cols = max(1, int(math.ceil(width_mm / self.cell)))
        self.rows = max(1, int(math.ceil(height_mm / self.cell)))
        self.data = [0.0] * (self.rows * self.cols)

    def _index(self, row: int, col: int) -> int:
        return row * self.cols + col

    def _clip_col(self, x: float) -> int:
        return min(self.cols - 1, max(0, int(x / self.cell)))

    def _clip_row(self, y: float) -> int:
        return min(self.rows - 1, max(0, int(y / self.cell)))

    def add_point(self, x: float, y: float, weight: float) -> None:
        self.data[self._index(self._clip_row(y), self._clip_col(x))] += weight

    def add_box(self, box: Sequence[float], weight: float) -> None:
        c0, c1 = self._clip_col(box[0]), self._clip_col(box[2])
        r0, r1 = self._clip_row(box[1]), self._clip_row(box[3])
        footprint = (c1 - c0 + 1) * (r1 - r0 + 1)
        share = weight / max(1, footprint)
        for row in range(r0, r1 + 1):
            start = self._index(row, c0)
            for offset in range(c1 - c0 + 1):
                self.data[start + offset] += share

    def zero_box(self, box: Sequence[float]) -> None:
        c0, c1 = self._clip_col(box[0]), self._clip_col(box[2])
        r0, r1 = self._clip_row(box[1]), self._clip_row(box[3])
        for row in range(r0, r1 + 1):
            start = self._index(row, c0)
            for offset in range(c1 - c0 + 1):
                self.data[start + offset] = 0.0

    def fill_box(self, box: Sequence[float], weight: float) -> None:
        c0, c1 = self._clip_col(box[0]), self._clip_col(box[2])
        r0, r1 = self._clip_row(box[1]), self._clip_row(box[3])
        for row in range(r0, r1 + 1):
            start = self._index(row, c0)
            for offset in range(c1 - c0 + 1):
                self.data[start + offset] += weight

    def blur(self, sigma: float = 1.4) -> "HeatGrid":
        radius = max(1, int(math.ceil(sigma * 3)))
        kernel = [
            math.exp(-(index**2) / (2.0 * sigma * sigma))
            for index in range(-radius, radius + 1)
        ]
        total = sum(kernel) or 1.0
        kernel = [value / total for value in kernel]
        tmp = [0.0] * len(self.data)
        out = HeatGrid(self.cols * self.cell, self.rows * self.cell, self.cell)
        out.cols, out.rows = self.cols, self.rows
        out.data = [0.0] * len(self.data)
        for row in range(self.rows):
            base = row * self.cols
            for col in range(self.cols):
                acc = 0.0
                for tap, weight in enumerate(kernel):
                    src = min(self.cols - 1, max(0, col + tap - radius))
                    acc += self.data[base + src] * weight
                tmp[base + col] = acc
        for col in range(self.cols):
            for row in range(self.rows):
                acc = 0.0
                for tap, weight in enumerate(kernel):
                    src = min(self.rows - 1, max(0, row + tap - radius))
                    acc += tmp[src * self.cols + col] * weight
                out.data[row * self.cols + col] = acc
        return out

    def normalize(self) -> "HeatGrid":
        peak = max(self.data) if self.data else 0.0
        out = HeatGrid(self.cols * self.cell, self.rows * self.cell, self.cell)
        out.cols, out.rows = self.cols, self.rows
        if peak <= 0:
            out.data = [0.0] * len(self.data)
            return out
        out.data = [value / peak for value in self.data]
        return out

    def at(self, row: int, col: int) -> float:
        return self.data[self._index(row, col)]

    def copy(self) -> "HeatGrid":
        out = HeatGrid(self.cols * self.cell, self.rows * self.cell, self.cell)
        out.cols, out.rows = self.cols, self.rows
        out.data = list(self.data)
        return out

    def set_at_least(self, x: float, y: float, value: float) -> None:
        index = self._index(self._clip_row(y), self._clip_col(x))
        if value > self.data[index]:
            self.data[index] = value

    def row_means(self) -> list[float]:
        means: list[float] = []
        for row in range(self.rows):
            start = self._index(row, 0)
            total = sum(self.data[start : start + self.cols])
            means.append(total / self.cols)
        return means

    def row_maxima(self) -> list[float]:
        maxima: list[float] = []
        for row in range(self.rows):
            start = self._index(row, 0)
            maxima.append(max(self.data[start : start + self.cols]))
        return maxima

    def column_maxima(self, row_mask: Sequence[bool]) -> list[float]:
        out = [0.0] * self.cols
        for row, keep in enumerate(row_mask):
            if not keep or row < 0 or row >= self.rows:
                continue
            start = self._index(row, 0)
            for col in range(self.cols):
                value = self.data[start + col]
                if value > out[col]:
                    out[col] = value
        return out

    def row_maxima_window(self, r0: int, r1: int, c0: int, c1: int) -> list[float]:
        r0 = max(0, r0)
        r1 = min(self.rows, r1)
        c0 = max(0, c0)
        c1 = min(self.cols, c1)
        if r1 <= r0 or c1 <= c0:
            return []
        out: list[float] = []
        for row in range(r0, r1):
            start = self._index(row, 0)
            out.append(max(self.data[start + c0 : start + c1]))
        return out

    def col_maxima_window(self, r0: int, r1: int, c0: int, c1: int) -> list[float]:
        r0 = max(0, r0)
        r1 = min(self.rows, r1)
        c0 = max(0, c0)
        c1 = min(self.cols, c1)
        if r1 <= r0 or c1 <= c0:
            return []
        out = [0.0] * (c1 - c0)
        for row in range(r0, r1):
            start = self._index(row, 0)
            for col in range(c0, c1):
                value = self.data[start + col]
                idx = col - c0
                if value > out[idx]:
                    out[idx] = value
        return out

    def bbox_ge(
        self,
        tau: float,
        r0: int = 0,
        r1: int | None = None,
        c0: int = 0,
        c1: int | None = None,
        min_cells: int = 8,
    ) -> list[float] | None:
        r0 = max(0, r0)
        c0 = max(0, c0)
        r1 = self.rows if r1 is None else min(self.rows, r1)
        c1 = self.cols if c1 is None else min(self.cols, c1)
        min_r = min_c = max_r = max_c = None
        count = 0
        for row in range(r0, r1):
            start = self._index(row, 0)
            for col in range(c0, c1):
                if self.data[start + col] < tau:
                    continue
                count += 1
                min_r = row if min_r is None else min(min_r, row)
                max_r = row if max_r is None else max(max_r, row)
                min_c = col if min_c is None else min(min_c, col)
                max_c = col if max_c is None else max(max_c, col)
        if count < min_cells or min_r is None or min_c is None:
            return None
        return [
            round(min_c * self.cell, 1),
            round(min_r * self.cell, 1),
            round((max_c + 1) * self.cell, 1),
            round((max_r + 1) * self.cell, 1),
        ]

    @classmethod
    def wrap(
        cls,
        values: Sequence[float],
        rows: int,
        cols: int,
        cell: float = 8.0,
    ) -> "HeatGrid":
        grid = cls(cols * cell, rows * cell, cell)
        grid.rows = int(rows)
        grid.cols = int(cols)
        if len(values) != grid.rows * grid.cols:
            raise ValueError("heat wrap size mismatch")
        grid.data = [float(value) for value in values]
        return grid

    def local_maxima(self, threshold: float, win: int = 7) -> list[dict]:
        half = max(1, win // 2)
        peaks: list[dict] = []
        for row in range(self.rows):
            for col in range(self.cols):
                value = self.data[self._index(row, col)]
                if value < threshold:
                    continue
                taller = False
                r0, r1 = max(0, row - half), min(self.rows, row + half + 1)
                c0, c1 = max(0, col - half), min(self.cols, col + half + 1)
                for rr in range(r0, r1):
                    start = self._index(rr, c0)
                    for offset in range(c1 - c0):
                        if self.data[start + offset] > value:
                            taller = True
                            break
                    if taller:
                        break
                if taller:
                    continue
                xy = ((col + 0.5) * self.cell, (row + 0.5) * self.cell)
                pad = self.cell * 1.5
                peaks.append(
                    {
                        "id": len(peaks),
                        "xy": xy,
                        "bbox": [xy[0] - pad, xy[1] - pad, xy[0] + pad, xy[1] + pad],
                        "cells": 1,
                        "heat": float(value),
                    }
                )
        return peaks
