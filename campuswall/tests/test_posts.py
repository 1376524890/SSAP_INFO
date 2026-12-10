"""Field parsing and identity of post records. These need no display and no platform."""
import unittest
from datetime import datetime

from collector import posts

ZONE = posts.CAMPUS_TIME
NOW = datetime(2026, 12, 10, 8, 0, tzinfo=ZONE)      # a Thursday


def make(**overrides):
    """A record as the collector produces one, with the fields a test wants to change."""
    fields = dict(source=posts.SOURCE, board_type="today", rank=1, collected_at=NOW,
                  content="图书馆周末几点开门", published_text="昨天20:53", view_text="5879",
                  like_text="89", comment_text="9", interaction_text="68")
    fields.update(overrides)
    return posts.Post(**fields)


class TimeLabelTest(unittest.TestCase):
    def test_labels_the_boards_show(self):
        cases = {
            "昨天20:53": (datetime(2026, 12, 9, 20, 53, tzinfo=ZONE), "minute"),
            "昨天 17:08": (datetime(2026, 12, 9, 17, 8, tzinfo=ZONE), "minute"),
            "今天07:55": (datetime(2026, 12, 10, 7, 55, tzinfo=ZONE), "minute"),
            "前天 22:10": (datetime(2026, 12, 8, 22, 10, tzinfo=ZONE), "minute"),
            "刚刚": (NOW, "minute"),
            "45分钟前": (datetime(2026, 12, 10, 7, 15, tzinfo=ZONE), "minute"),
            "13小时前": (datetime(2026, 12, 9, 19, 0, tzinfo=ZONE), "minute"),
            "2026-11-30 10:00": (datetime(2026, 11, 30, 10, 0, tzinfo=ZONE), "minute"),
        }
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(posts.parse_time(label, NOW), expected)

    def test_day_only_labels_state_a_day_not_a_time(self):
        moment, precision = posts.parse_time("3天前", NOW)
        self.assertEqual((moment, precision), (datetime(2026, 12, 7, tzinfo=ZONE), "day"))

    def test_day_without_year_is_the_one_not_in_the_future(self):
        self.assertEqual(posts.parse_time("12-04", NOW), (datetime(2026, 12, 4, tzinfo=ZONE), "day"))
        self.assertEqual(posts.parse_time("12-11", NOW), (datetime(2025, 12, 11, tzinfo=ZONE), "day"))

    def test_label_that_is_not_understood_stays_empty(self):
        self.assertEqual(posts.parse_time(" sometime ", NOW), (None, None))
        self.assertEqual(posts.parse_time("", NOW), (None, None))
        self.assertEqual(posts.parse_time("25:70", NOW), (None, None))


class CountLabelTest(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(posts.parse_count("5879"), 5879)
        self.assertEqual(posts.parse_count("0"), 0)
        self.assertEqual(posts.parse_count(" 12 "), 12)

    def test_wan_is_the_pages_own_rounding(self):
        self.assertEqual(posts.parse_count("1.2万"), 12000)
        self.assertEqual(posts.parse_count("10万+"), 100000)

    def test_text_that_is_not_a_count_is_not_a_count(self):
        self.assertIsNone(posts.parse_count(""))
        self.assertIsNone(posts.parse_count("很多"))
        self.assertIsNone(posts.parse_count("蹲蹲"))


class PostRecordTest(unittest.TestCase):
    def test_one_post_on_two_boards_is_one_post(self):
        # The same post reads the same on both boards; only its rank and counts differ.
        today = make()
        week = make(board_type="week", rank=7, published_text="昨天 20:53",
                     view_text="6001", like_text="90")
        self.assertEqual(today.post_key, week.post_key)
        self.assertNotEqual(today.content_hash, make(content="另一条帖子").content_hash)

    def test_two_posts_that_differ_only_in_case_stay_two(self):
        # Read off the real weekly board: two posts, one day apart in nothing but a capital.
        self.assertNotEqual(make(content="stop asian hate").post_key,
                            make(content="Stop asian hate").post_key)
        self.assertEqual(make(content=" 图书馆周末几点开门 ").post_key, make().post_key)

    def test_same_text_on_another_day_is_another_post(self):
        self.assertNotEqual(make().post_key, make(published_text="今天20:53").post_key)
        self.assertNotEqual(make().post_key, make(published_text="3天前").post_key)

    def test_field_that_could_not_be_read_is_left_empty_and_flagged(self):
        post = make(like_text="很多", interaction_text="")
        self.assertIsNone(post.like_count)
        self.assertIsNone(post.interaction_count)
        self.assertEqual(post.flags, ["unreadable_like"])
        self.assertTrue(post.needs_review)
        self.assertLess(post.confidence, 1)

    def test_content_that_was_not_read_needs_review(self):
        post = make(content="  ")
        self.assertIn("empty_content", post.flags)
        self.assertTrue(post.needs_review)

    def test_record_keeps_what_the_page_showed(self):
        record = make().to_dict()
        self.assertEqual(record["page_text"]["views"], "5879")
        self.assertEqual(record["published_at"], "2026-12-09T20:53:00+08:00")
        self.assertEqual((record["view_count"], record["like_count"], record["comment_count"],
                          record["interaction_count"]), (5879, 89, 9, 68))
        self.assertEqual((record["extraction_method"], record["confidence"], record["needs_review"]),
                         ("page_text", 1.0, False))


if __name__ == "__main__":
    unittest.main()
