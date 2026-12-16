"""The categorical charts (nullius/charts.py): scales, gaps, checks and the style registry."""

import unittest

from nullius import charts as c


def metric(*values, label="Metric", fmt=c.number):
    return c.Metric(label, tuple(c.Value(label=f"run {i}", value=v, text="–" if v is None else str(v))
                                      for i, v in enumerate(values)), fmt)


def shapes(panel, cls):
    return [m for m in panel.marks if cls in m.cls.split()]


def span(t):
    """Where a one-line text runs, measured here from its anchor and the module's text width."""
    w = c._width(t.lines[0])
    x0 = {"start": t.x, "end": t.x - w, "middle": t.x - w / 2}[t.anchor]
    return x0, x0 + w


def x_labels(panel):
    """The tick labels under the plot, left to right, and the x of each vertical gridline."""
    labels = sorted((t for t in panel.texts if t.cls == "tick" and t.y > max(m.y2 for m in panel.marks if m.cls == "grid")),
                    key=lambda t: t.x)
    return labels, sorted({m.x for m in panel.marks if m.cls == "grid" and m.x == m.x2})


class Ticks(unittest.TestCase):
    def test_round_steps_enclose_the_range(self):
        self.assertEqual(c.nice_ticks(0, 1), (0, 0.25, 0.5, 0.75, 1))
        self.assertEqual(c.nice_ticks(-3, 5), (-4, -2, 0, 2, 4, 6))
        self.assertEqual(c.nice_ticks(0.0012, 0.0031)[0], 0.001)
        self.assertEqual(c.nice_ticks(0, 3, step_min=1), (0, 1, 2, 3))       # whole counts never step below one

    def test_wide_tick_labels_take_fewer_ticks_and_every_gridline_keeps_its_label(self):
        for fmt, expected in ((lambda v, step, top: f"${v:.2f}", ["$0.00", "$25.00", "$50.00", "$75.00", "$100.00"]),
                              (lambda v, step, top: f"${v:.4f}", ["$0.0000", "$50.0000", "$100.0000"])):
            labels, grid = x_labels(c.bars(metric(0, 32, 85, 4, fmt=fmt)))
            self.assertEqual([t.lines[0] for t in labels], expected)
            self.assertEqual(len(grid), len(expected))                                   # a label on every gridline
            spans = [span(t) for t in labels]
            self.assertTrue(all(a[1] + 6 <= b[0] for a, b in zip(spans, spans[1:])), spans)    # and none touching

    def test_each_x_label_is_centred_on_its_gridline_where_the_panel_has_room(self):
        labels, grid = x_labels(c.scatter(metric(0, 0.5, fmt=lambda v, step, top: f"${v:.2f}"), metric(0.4, 0.7)))
        self.assertEqual([(t.x, t.anchor) for t in labels], [(x, "middle") for x in grid])
        labels, grid = x_labels(c.bars(metric(0, 32, 85, 4, fmt=lambda v, step, top: f"${v:.2f}")))
        self.assertEqual((labels[0].x, labels[0].anchor), (0, "start"))          # no room before the first: the panel's edge
        self.assertEqual([(t.x, t.anchor) for t in labels[1:]], [(x, "middle") for x in grid[1:]])

    def test_one_value_still_has_a_range(self):
        ticks = c.nice_ticks(5, 5)
        self.assertLess(ticks[0], 5); self.assertGreater(ticks[-1], 5)


class Bars(unittest.TestCase):
    def test_a_bar_per_present_value_from_zero_on_the_metric_s_own_axis(self):
        p = c.bars(metric(2, 4))
        bars = shapes(p, "bar")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0].x, bars[1].x)                       # both grow from zero
        self.assertAlmostEqual(bars[1].w, 2 * bars[0].w, delta=0.1)
        ticks = [t.lines[0] for t in p.texts if t.cls == "tick"]
        self.assertEqual(ticks[0], "0")

    def test_a_missing_value_is_a_gap_with_no_mark_never_zero(self):
        p = c.bars(metric(3, None))
        self.assertEqual(len(shapes(p, "bar")), 1)
        self.assertIn(("run 1", "–"), p.table[1])
        self.assertIn(("–",), [t.lines for t in p.texts if "none" in t.cls.split()])

    def test_zero_and_negative_values_show_a_mark_on_each_side_of_zero(self):
        p = c.bars(metric(-2, 0, 3))
        neg, zero, pos = shapes(p, "bar")
        self.assertGreater(zero.w, 0)                                # a real zero is still drawn
        self.assertAlmostEqual(neg.x + neg.w, zero.x, delta=0.01)    # the negative bar ends at zero
        self.assertEqual(pos.x, zero.x)
        self.assertIn("0", [t.lines[0] for t in p.texts if t.cls == "tick"])

    def test_a_check_is_drawn_hollow_and_named(self):
        m = c.Metric("M", (c.Value("agent", 1, "1"), c.Value("oracle", 2, "2", check=True)))
        p = c.bars(m)
        self.assertEqual([b.cls for b in shapes(p, "bar")], ["bar", "bar check"])
        self.assertEqual(p.table[1][1][0], "oracle (check)")

    def test_the_baseline_is_a_reference_mark_at_its_value_in_each_row(self):
        m = c.Metric("M", (c.Value("a", 2, "2", baseline=True), c.Value("b", 4, "4", "+2")))
        p = c.bars(m)
        refs = shapes(p, "ref")
        a, b = shapes(p, "bar")
        self.assertEqual(len(refs), 2)                               # across each row's band, never its name
        self.assertEqual({r.x for r in refs}, {round(a.x + a.w, 2)})
        self.assertEqual(p.table[1], (("a (baseline)", "2"), ("b", "4 +2")))
        alone = c.bars(c.Metric("M", (c.Value("a", 2, "2", baseline=True),)))
        self.assertEqual((len(shapes(alone, "bar")), shapes(alone, "ref")), (1, []))   # a single run has no reference line

    def test_a_long_name_wraps_never_clips(self):
        name = "agent " * 30
        p = c.bars(c.Metric("M", (c.Value(name, 1, "1"),)))
        label = next(t for t in p.texts if t.cls == "label")
        self.assertGreater(len(label.lines), 1)
        self.assertEqual(" ".join(label.lines), name.strip())


class Dots(unittest.TestCase):
    def test_the_axis_is_around_the_values_so_close_values_stay_apart(self):
        p = c.dots(metric(0.81, 0.83))
        a, b = shapes(p, "dot")
        self.assertGreater(b.x - a.x, 50)
        self.assertNotEqual([t.lines[0] for t in p.texts if t.cls == "tick"][0], "0")

    def test_a_gap_has_no_dot_and_no_track(self):
        p = c.dots(metric(1, None))
        self.assertEqual((len(shapes(p, "dot")), len(shapes(p, "track"))), (1, 1))

    def test_a_reading_never_passes_the_panel_s_right_edge(self):
        m = c.Metric("Solved", (c.Value("a", 1234, "1234/2000"), c.Value("b", 1500, "1500/2000")))
        for draw in (c.dots, c.bars):
            readings = [t for t in draw(m).texts if t.cls == "value"]
            self.assertEqual(len(readings), 2)
            self.assertLessEqual(max(span(t)[1] for t in readings), c.WIDTH, draw.__name__)


class Scatter(unittest.TestCase):
    def test_logo_tiles_keep_exact_tooltips_and_distinct_centres(self):
        values = (c.Value("A", 40, "40", tag="A", key="a"), c.Value("B", 40, "40", tag="B", key="b"))
        panel = c.scatter(c.Metric("Time", values, bounds=(0, None)), c.Metric("Overall", values), tiles=True)
        tiles = [m for m in panel.marks if m.shape == "tile"]
        self.assertEqual({m.key for m in tiles}, {"a", "b"})
        self.assertEqual(len({(m.x, m.y) for m in tiles}), 2)
        self.assertTrue(all("Time 40" in m.title for m in tiles))
        self.assertFalse(any(t.cls == "label" for t in panel.texts))

    def test_every_run_keeps_its_own_dot_and_tag_and_ties_sit_around_one_place(self):
        x, y = metric(40, 40, 40, 40, label="Trials"), metric(0, 0, 0, 3, label="Broke")
        p = c.scatter(x, y)
        dots = shapes(p, "dot")
        self.assertEqual(len(dots), 4)
        self.assertEqual(len({(d.x, d.y) for d in dots}), 4)                    # three at one place, set apart
        self.assertEqual(sorted(t.lines[0] for t in p.texts if t.cls == "tag"), ["1", "2", "3", "4"])
        self.assertEqual([t.lines[0] for t in p.texts if t.cls.startswith("label")], ["1. run 0", "2. run 1", "3. run 2", "4. run 3"])
        self.assertEqual(p.table[0], ("Name", "Trials", "Broke"))
        self.assertTrue(dots[0].title.startswith("1 run 0: Trials 40, Broke 0"))

    def test_logo_tiles_and_two_line_labels_do_not_overlap(self):
        x = c.Metric("Time", tuple(c.Value(name, value, str(value), tag=name, note="2.2.2", key=str(i))
                                   for i, (name, value) in enumerate((("Alpha", 40), ("Bravo", 40), ("Charlie", 40), ("Delta", 40)))))
        p = c.scatter(x, c.Metric("Overall", tuple(c.Value(v.name, .75, "75%") for v in x.values)), tiles=True)
        tiles = [(m.x-11, m.y-11, m.x+11, m.y+11) for m in p.marks if m.shape == "tile"]
        labels = []
        for t in (t for t in p.texts if t.key):
            width = c._TAG_W * max(map(len, t.lines))
            left = {"start": t.x, "middle": t.x-width/2, "end": t.x-width}[t.anchor]
            labels.append((left, t.y-c._TAG_H+3, left+width, t.y+3+15*(len(t.lines)-1)))
        self.assertEqual(len(labels), 4)
        for i, box in enumerate(tiles + labels):
            for other in (tiles + labels)[i+1:]:    # measured here, not by the placement's own predicate
                wide, high = (min(box[k+2], other[k+2]) - max(box[k], other[k]) for k in (0, 1))
                self.assertFalse(wide > 0 and high > 0, (box, other))

    def test_tags_stay_inside_the_plot_and_clear_of_each_other(self):
        cluster = [(0.40 + k * 0.002, 1 + k * 0.01) for k in range(7)]           # a tight cluster
        close = [(0.87, 0.02), (0.64, 0.9), (0.51, 0.515), (0.51, 0.495), (0.5, 0.46)]     # 3 and 4 nearly at one place
        for values in (cluster, close):
            p = c.scatter(metric(*[a for a, _ in values]), metric(*[b for _, b in values]))
            boxes = []
            for t in (t for t in p.texts if t.cls == "tag"):
                w = c._TAG_W * len(t.lines[0])
                x0 = {"start": t.x, "end": t.x - w, "middle": t.x - w / 2}[t.anchor]
                boxes.append((x0, t.y - c._TAG_H + 3, x0 + w, t.y + 3))
            self.assertEqual(len(boxes), len(values))
            for i, box in enumerate(boxes):
                self.assertGreaterEqual(box[0], c._S_LEFT); self.assertLessEqual(box[2], c.WIDTH - 8)
                for other in boxes[i + 1:]:      # measured here, not by the placement's own predicate
                    wide, high = (min(box[k + 2], other[k + 2]) - max(box[k], other[k]) for k in (0, 1))
                    self.assertFalse(wide > 0 and high > 0, (values, box, other))

    def test_the_left_margin_fits_the_longest_y_label(self):
        p = c.scatter(metric(0.4, 0.5, 0.6), metric(0.0012, 0.0016, 0.0019, fmt=lambda v, step, top: f"${v:.4f}"))
        frame = min(m.x for m in p.marks if m.cls == "grid" and m.y == m.y2)
        ys = [t for t in p.texts if t.cls == "tick" and t.anchor == "end" and t.x < frame]
        self.assertEqual(len(ys), 5)
        self.assertGreaterEqual(min(span(t)[0] for t in ys), 0)                  # inside the panel
        self.assertLessEqual(max(span(t)[1] for t in ys), frame)                 # and clear of the plot

    def test_a_tag_is_the_caller_s_and_a_run_missing_either_value_has_no_dot(self):
        x = c.Metric("X", (c.Value("a", 1, "1", tag="3"), c.Value("b", None, "–", tag="5"), c.Value("d", 2, "2", tag="6")))
        p = c.scatter(x, metric(1, 2, 3))
        self.assertEqual(len(shapes(p, "dot")), 2)
        self.assertEqual(sorted(t.lines[0] for t in p.texts if t.cls == "tag"), ["3", "6"])
        self.assertIn("label none", [t.cls for t in p.texts if t.lines[0].startswith("5")])
        numbered = c.Metric("X", (c.Value("3. a", 1, "1", tag="3"), c.Value("b", 2, "2", tag="4")))
        self.assertEqual([t.lines[0] for t in c.scatter(numbered, numbered).texts if t.cls == "label"], ["3. a", "4. b"])


class Series(unittest.TestCase):
    def test_marks_carry_their_series_cycling_after_eight_and_a_check_stays_hollow(self):
        values = tuple(c.Value(f"run {n}", n, str(n), series=n, check=n == 3) for n in range(1, 11))
        bars = shapes(c.bars(c.Metric("M", values)), "bar")
        self.assertEqual([b.cls for b in bars][:3], ["bar s1", "bar s2", "bar s3 check"])
        self.assertEqual([b.cls.split()[1] for b in bars][7:], ["s8", "s1", "s2"])
        dots = shapes(c.dots(c.Metric("M", values)), "dot")
        self.assertEqual([d.cls.split()[1] for d in dots], [b.cls.split()[1] for b in bars])
        self.assertEqual(c.bars(metric(1, 2)).marks[-1].cls, "bar")                # no series: no colour class

    def test_a_scatter_s_dots_and_key_share_each_run_s_colour(self):
        x = c.Metric("X", tuple(c.Value(f"run {n}", n, str(n), series=n, tag=str(n)) for n in (1, 2, 9)))
        p = c.scatter(x, x)
        self.assertEqual([m.cls for m in shapes(p, "dot")], ["dot s1", "dot s2", "dot s1"])
        self.assertEqual([m.cls for m in shapes(p, "swatch")], ["swatch s1", "swatch s2", "swatch s1"])
        self.assertEqual([t.lines[0] for t in p.texts if t.cls == "label"], ["1. run 1", "2. run 2", "9. run 9"])   # the name too


class Registry(unittest.TestCase):
    def test_each_style_names_the_metrics_it_draws_one_panel_from(self):
        self.assertEqual({k: s.axes for k, s in c.STYLES.items()}, {"bars": ("Metric",), "dots": ("Metric",), "scatter": ("X", "Y")})
        for key, s in c.STYLES.items():
            p = s.draw(*(metric(1, 2, label=a) for a in s.axes))
            self.assertIsInstance(p, c.Panel, key)
            self.assertTrue(s.label)
        self.assertEqual(c.STYLES["scatter"].draw(metric(1, label="A"), metric(2, label="B")).title, "B by A")


if __name__ == "__main__":
    unittest.main()
