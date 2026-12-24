import unittest
from scripts.youtube_engagement_feedback import build_feedback, retention_insights

class EngagementFeedbackTests(unittest.TestCase):
    def test_retention_ratio_is_not_misread_as_seconds(self):
        rows = [
            {"elapsedVideoTimeRatio": "0", "audienceWatchRatio": "1.0"},
            {"elapsedVideoTimeRatio": "0.1", "audienceWatchRatio": "0.7"},
            {"elapsedVideoTimeRatio": "0.2", "audienceWatchRatio": "0.6"},
        ]
        result = retention_insights(rows)
        self.assertEqual(result["position_unit"], "video_ratio")
        self.assertAlmostEqual(result["points"][1]["position"], 0.1)
        self.assertIsNone(result["first_30s_change_pp"])

    def test_duration_maps_ratio_to_seconds_and_flags_hook_drop(self):
        rows = [
            {"elapsedVideoTimeRatio": "0", "audienceWatchRatio": "1.0"},
            {"elapsedVideoTimeRatio": "0.1", "audienceWatchRatio": "0.7"},
            {"elapsedVideoTimeRatio": "0.2", "audienceWatchRatio": "0.6"},
        ]
        result = retention_insights(rows, duration_seconds=300)
        self.assertEqual(result["position_unit"], "seconds")
        self.assertEqual(result["points"][1]["position"], 30)
        self.assertEqual(result["first_30s_change_pp"], -30)

    def test_video_metrics_produce_actionable_packaging_recommendation(self):
        result = build_feedback([{
            "video": "abc", "views": "1000", "averageViewDuration": "80",
            "averageViewPercentage": "20", "impressionsCtr": "2.5",
            "subscribersGained": "4"
        }])
        self.assertEqual(result["sample_size"], 1)
        self.assertTrue(any("Packaging" in item for item in result["recommendations"]))

if __name__ == "__main__":
    unittest.main()
