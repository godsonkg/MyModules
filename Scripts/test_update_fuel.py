import http.client
import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from urllib.error import HTTPError, URLError
from pathlib import Path
from unittest.mock import Mock, patch

import update_fuel


OFFICIAL_INDEX = "<index>"
OFFICIAL_ARTICLE = "<article>"
REFERENCE_PAGE = "<reference>"


def existing_data() -> dict:
    return {
        "province": "广东",
        "city": "广州",
        "updated_at": "2026-09-01",
        "unit": "元/升",
        "price_type": "old",
        "items": [
            {"name": "92#", "price": 7.1},
            {"name": "95#", "price": 7.7},
            {"name": "98#", "price": 9.9},
            {"name": "0# 柴油", "price": 6.8},
        ],
        "reference_updated_at": "2026-09-01",
    }


class UpdateFuelTests(unittest.TestCase):
    def setUp(self) -> None:
        # Failure fixtures must not emit real GitHub error annotations.
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output = Path(self.temp_dir.name) / "fuel.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_existing(self) -> None:
        self.output.write_text(
            json.dumps(existing_data(), ensure_ascii=False), encoding="utf-8"
        )

    def run_update(self, reference_result):
        with (
            patch.object(
                update_fuel,
                "fetch_page",
                side_effect=[OFFICIAL_INDEX, OFFICIAL_ARTICLE],
            ),
            patch.object(
                update_fuel,
                "find_latest_official_article",
                return_value=("https://official.example/article", "2026-09-15"),
            ),
            patch.object(
                update_fuel,
                "parse_official_prices",
                return_value=[7.2, 7.8, 6.9],
            ),
            patch.object(
                update_fuel, "fetch_reference_prices", return_value=reference_result
            ),
        ):
            return update_fuel.update_file(
                self.output,
                "https://official.example/index",
                "https://reference.example/price",
            )

    def test_optional_reference_failure_keeps_98_and_updates_official_prices(self):
        self.write_existing()

        changed = self.run_update(None)

        self.assertTrue(changed)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([7.2, 7.8, 9.9, 6.9], update_fuel.current_prices(data))
        self.assertEqual("2026-09-15", data["updated_at"])
        self.assertEqual("2026-09-01", data["reference_updated_at"])
        self.assertEqual("retained", data["reference_state"])

    def test_without_historical_98_still_publishes_official_prices(self):
        self.assertTrue(self.run_update(None))
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([7.2, 7.8, None, 6.9], update_fuel.current_prices(data))
        self.assertEqual("unavailable", data["reference_state"])

    def test_repeated_reference_failure_does_not_rewrite_unchanged_fallback(self):
        self.write_existing()
        self.assertTrue(self.run_update(None))

        self.assertFalse(self.run_update(None))

    def test_next_day_verification_advances_checked_date_without_changing_prices(self):
        self.write_existing()
        with patch.object(update_fuel, "china_today", return_value="2026-10-29"):
            self.assertTrue(self.run_update(None))
        with patch.object(update_fuel, "china_today", return_value="2026-10-30"):
            self.assertTrue(self.run_update(None))
            self.assertFalse(self.run_update(None))
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual("2026-10-30", data["checked_at"])
        self.assertEqual("2026-09-15", data["updated_at"])
        self.assertEqual([7.2, 7.8, 9.9, 6.9], update_fuel.current_prices(data))

    def test_official_network_failure_does_not_refresh_checked_date(self):
        self.write_existing()
        before = self.output.read_bytes()
        with patch.object(update_fuel, "fetch_page", side_effect=update_fuel.NetworkError()):
            with self.assertRaises(update_fuel.NetworkError):
                update_fuel.update_file(self.output, "https://official.example", "https://reference.example")
        self.assertEqual(before, self.output.read_bytes())

    def test_reference_recovery_refreshes_98_price(self):
        self.write_existing()

        changed = self.run_update(("2026-09-19", [7.2, 7.8, 10.1, 6.9]))

        self.assertTrue(changed)
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([7.2, 7.8, 10.1, 6.9], update_fuel.current_prices(data))
        self.assertEqual("2026-09-19", data["reference_updated_at"])
        self.assertIn("已与本轮官方调价同步", data["reference_status"])

    def test_reference_parser_error_is_soft_failure(self):
        with (
            patch.object(update_fuel, "fetch_page", return_value=REFERENCE_PAGE),
            patch.object(
                update_fuel,
                "parse_reference_prices",
                side_effect=ValueError("layout changed"),
            ),
        ):
            self.assertIsNone(
                update_fuel.fetch_reference_prices("https://reference.example/price")
            )


# 2026-10-16 实际列表页结构：最新一条是“不作调整”公告，它没有价格表。
REAL_INDEX = """
<ul>
<li><a href="https://drc.gd.gov.cn/spjg/content/post_4967005.html" target="_blank">2026年10月15日成品油价格不作调整</a></li>
<li><a href="https://drc.gd.gov.cn/spjg/content/post_4960319.html" target="_blank">2026年9月24日24时起成品油价格调整</a></li>
<li><a href="https://drc.gd.gov.cn/spjg/content/post_4954696.html" target="_blank">2026年9月11日24时起成品油价格调整</a></li>
<li><a href="https://drc.gd.gov.cn/spjg/content/post_4864791.html" target="_blank">2026年3月9日24时起成品油价格按机制调整</a></li>
</ul>
"""

ADJUSTMENT_ARTICLE = """
<html><head><script>var junk = "92号汽油 99999 99999 19.99";</script>
<style>.x{content:"0号柴油"}</style></head><body>
<table>
<tr><td>品种</td><td>批发价（元/吨）</td><td>零售价（元/吨）</td><td>零售价（元/升）</td></tr>
<tr><td>92号汽油</td><td>10910</td><td>11650</td><td>8.63</td></tr>
<tr><td>95号汽油</td><td>11780</td><td>12520</td><td>9.35</td></tr>
<tr><td>0号柴油</td><td>9870</td><td>10630</td><td>8.31</td></tr>
</table></body></html>
"""


def data_matching_0924() -> dict:
    return {
        "province": "广东",
        "city": "广州",
        "updated_at": "2026-09-24",
        "unit": "元/升",
        "price_type": "92#/95#/柴油为广东省最高零售价；98#暂沿用最近一次广州参考价",
        "items": [
            {"name": "92#", "price": 8.63},
            {"name": "95#", "price": 9.35},
            {"name": "98#", "price": 11.0},
            {"name": "0# 柴油", "price": 8.31},
        ],
        "source_url": "https://drc.gd.gov.cn/spjg/content/post_4960319.html",
        "reference_updated_at": "2026-09-13",
    }


class OfficialNoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(redirect_stdout(io.StringIO()))
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output = Path(self.temp_dir.name) / "fuel.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_latest_article_skips_no_adjustment_notice(self):
        url, date = update_fuel.find_latest_official_article(REAL_INDEX)
        self.assertEqual("https://drc.gd.gov.cn/spjg/content/post_4960319.html", url)
        self.assertEqual("2026-09-24", date)

    def test_latest_notice_reports_no_adjustment(self):
        notice = update_fuel.find_latest_notice(REAL_INDEX)
        self.assertEqual("2026-10-15", notice.date)
        self.assertFalse(notice.adjusted)
        self.assertEqual("2026年10月15日成品油价格不作调整", notice.title)

    def test_new_prices_wait_until_midnight_china_time(self):
        with patch.object(update_fuel, "china_today", return_value="2026-09-24"):
            self.assertEqual("2026-09-11", update_fuel.find_latest_official_article(REAL_INDEX)[1])
        with patch.object(update_fuel, "china_today", return_value="2026-09-25"):
            self.assertEqual("2026-09-24", update_fuel.find_latest_official_article(REAL_INDEX)[1])

    def test_mechanism_adjustment_counts_as_adjustment(self):
        notices = update_fuel.find_official_notices(REAL_INDEX)
        self.assertEqual([False, True, True, True], [n.adjusted for n in notices])

    def test_index_with_only_no_adjustment_notices_is_an_error(self):
        index = REAL_INDEX.split("<li>")[0] + "<li>" + REAL_INDEX.split("<li>")[1]
        with self.assertRaisesRegex(ValueError, "未在广东省发改委列表找到"):
            update_fuel.find_latest_official_article(index)

    def test_parse_standard_price_table_ignores_scripts(self):
        self.assertEqual(
            [8.63, 9.35, 8.31],
            update_fuel.parse_official_prices(ADJUSTMENT_ARTICLE),
        )

    def test_parse_tolerates_alternative_layout(self):
        page = "<p>92#汽油（元/升）：8.63；95#汽油（元/升）：9.35；0#柴油（元/升）：8.31。</p>"
        self.assertEqual([8.63, 9.35, 8.31], update_fuel.parse_official_prices(page))

    def test_no_adjustment_round_keeps_prices_and_records_notice(self):
        self.output.write_text(
            json.dumps(data_matching_0924(), ensure_ascii=False), encoding="utf-8"
        )

        def run():
            with (
                patch.object(
                    update_fuel,
                    "fetch_page",
                    side_effect=[REAL_INDEX, ADJUSTMENT_ARTICLE],
                ),
                patch.object(update_fuel, "fetch_reference_prices", return_value=None),
            ):
                return update_fuel.update_file(
                    self.output,
                    "https://drc.gd.gov.cn/spjg/index.html",
                    "https://reference.example/price",
                )

        self.assertTrue(run())
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([8.63, 9.35, 11.0, 8.31], update_fuel.current_prices(data))
        self.assertEqual("2026-09-24", data["updated_at"])
        self.assertEqual("2026-10-15", data["latest_notice"]["date"])
        self.assertFalse(data["latest_notice"]["adjusted"])
        # 同一轮再次运行不应产生新提交
        self.assertFalse(run())

    def test_staleness_uses_latest_notice_date(self):
        data = data_matching_0924()
        data["updated_at"] = "2020-01-01"
        data["latest_notice"] = {"date": "2099-01-01"}
        self.output.write_text(json.dumps(data), encoding="utf-8")
        self.assertLessEqual(update_fuel.days_since_update(self.output), 0)


# 第三方参考页 2026-10-16 实际正文（日期后多了“起执行（展示日…）”）
REFERENCE_NEW = """
<p>2026年10月15日起执行（展示日 2026年10月16日），广州最新油价如下：
92号汽油为8.63元， 95号汽油为9.35元， 98号汽油为11.35元， 0号柴油为8.31元。</p>
<table><tr><td>油品类型</td><td>价格（元/升）</td></tr>
<tr><td>广州92#汽油</td><td>8.63</td></tr><tr><td>广州95#汽油</td><td>9.35</td></tr>
<tr><td>广州98#汽油</td><td>11.35</td></tr><tr><td>广州0#柴油</td><td>8.31</td></tr></table>
"""

REFERENCE_OLD = (
    "<p>2026年9月13日，广州最新油价如下：92号汽油为8.40元， 95号汽油为9.10元，"
    " 98号汽油为11.00元， 0号柴油为8.10元。</p>"
)


class ReferencePageTests(unittest.TestCase):
    def test_parses_current_layout(self):
        self.assertEqual(
            ("2026-10-15", [8.63, 9.35, 11.35, 8.31]),
            update_fuel.parse_reference_prices(REFERENCE_NEW),
        )

    def test_still_parses_previous_layout(self):
        self.assertEqual(
            ("2026-09-13", [8.4, 9.1, 11.0, 8.1]),
            update_fuel.parse_reference_prices(REFERENCE_OLD),
        )

    def test_falls_back_to_price_table_when_sentence_missing(self):
        page = REFERENCE_NEW.replace("98号汽油为11.35元，", "")
        self.assertEqual(
            [8.63, 9.35, 11.35, 8.31], update_fuel.parse_reference_prices(page)[1]
        )

    def test_missing_grade_is_an_error(self):
        page = REFERENCE_OLD.replace(" 98号汽油为11.00元，", "")
        with self.assertRaisesRegex(ValueError, "完整的广州油价字段"):
            update_fuel.parse_reference_prices(page)

    def test_conflicting_summary_and_table_is_rejected(self):
        with self.assertRaises(ValueError):
            update_fuel.parse_reference_prices(REFERENCE_NEW.replace("98号汽油为11.35元", "98号汽油为12.35元"))


class ReliabilityTests(unittest.TestCase):
    setUp = UpdateFuelTests.setUp
    tearDown = UpdateFuelTests.tearDown
    write_existing = UpdateFuelTests.write_existing
    run_update = UpdateFuelTests.run_update
    def test_nested_links_are_sorted_and_future_notices_not_applied(self):
        index = '<a href="/spjg/content/old">2026年9月24日24时起成品油价格调整</a>'
        index += '<a href="/spjg/content/new"><span>2026年10月29日</span>24 时起成品油价格调整</a>'
        with patch.object(update_fuel, "china_today", return_value="2026-10-29"):
            self.assertEqual("2026-09-24", update_fuel.find_latest_official_article(index)[1])
        with patch.object(update_fuel, "china_today", return_value="2026-10-30"):
            self.assertEqual("2026-10-29", update_fuel.find_latest_official_article(index)[1])

    def test_missing_price_never_borrows_from_next_row(self):
        page = ADJUSTMENT_ARTICLE.replace("<td>8.63</td>", "<td>待发布</td>")
        with self.assertRaises(ValueError):
            update_fuel.parse_official_prices(page)

    def test_duplicate_conflicting_price_rows_rejected(self):
        page = ADJUSTMENT_ARTICLE + '<table><tr><td>92号汽油</td><td>9.1</td></tr></table>'
        with self.assertRaises(ValueError):
            update_fuel.parse_official_prices(page)

    def test_transient_http_and_network_errors_are_retried(self):
        for error in (HTTPError("https://example.com", 522, "timeout", {}, None), URLError("unreachable")):
            with patch.object(update_fuel, "urlopen", side_effect=error) as fetch, patch.object(update_fuel.time, "sleep"):
                with self.assertRaises(update_fuel.NetworkError):
                    update_fuel.fetch_page("https://example.com")
                self.assertEqual(3, fetch.call_count)

    def test_permanent_http_error_is_not_retried(self):
        body = io.BytesIO()
        with patch.object(update_fuel, "urlopen", side_effect=HTTPError("https://example.com", 404, "missing", {}, body)) as fetch:
            with self.assertRaises(HTTPError):
                update_fuel.fetch_page("https://example.com")
            self.assertEqual(1, fetch.call_count)
            self.assertTrue(body.closed)

    def test_each_503_is_closed_before_backoff_or_final_failure(self):
        bodies = [io.BytesIO() for _ in range(3)]
        errors = [HTTPError("https://example.com", 503, "unavailable", {}, body) for body in bodies]
        closed_at_sleep = []
        with (
            patch.object(update_fuel, "urlopen", side_effect=errors),
            patch.object(update_fuel.time, "sleep", side_effect=lambda _: closed_at_sleep.append(
                sum(body.closed for body in bodies))),
        ):
            with self.assertRaises(update_fuel.NetworkError):
                update_fuel.fetch_page("https://example.com")
        self.assertEqual([1, 2], closed_at_sleep)
        self.assertTrue(all(body.closed for body in bodies))

    def test_three_proxy_timeouts_keep_https_tunnel_and_destination(self):
        attempts = []

        def timeout(client):
            attempts.append((type(client), client.host, client.port, client._tunnel_host, client._tunnel_port))
            raise TimeoutError("timed out")

        proxies = {"https": "http://proxy.example:8080", "http": "http://other.example:8888"}
        with (
            patch("urllib.request.getproxies", return_value=proxies),
            patch("urllib.request.proxy_bypass", return_value=False),
            patch.object(http.client.HTTPConnection, "connect", timeout),
            patch.object(update_fuel.time, "sleep"),
        ):
            with self.assertRaisesRegex(update_fuel.NetworkError, "timed out"):
                update_fuel.fetch_page(update_fuel.OFFICIAL_INDEX_URL)
        self.assertEqual([(http.client.HTTPSConnection, "proxy.example", 8080, "drc.gd.gov.cn", 443)] * 3,
                         attempts)

    def test_dual_stack_ipv4_first_all_failures_reported_and_sockets_closed(self):
        v6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 8080, 0, 0))
        v4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 8080))
        first, second = Mock(), Mock()
        first.connect.side_effect = TimeoutError("timed out")
        second.connect.side_effect = OSError(101, "Network is unreachable")
        with (
            patch("urllib.request.getproxies", return_value={"https": "http://proxy.example:8080"}),
            patch("urllib.request.proxy_bypass", return_value=False),
            patch("socket.getaddrinfo", return_value=[v6, v4]) as resolve,
            patch("socket.socket", side_effect=[first, second]),
        ):
            with self.assertRaisesRegex(update_fuel.NetworkError, "timed out.*Network is unreachable"):
                update_fuel.fetch_page(update_fuel.OFFICIAL_INDEX_URL, retries=1)
        self.assertEqual(("proxy.example", 8080), resolve.call_args.args[:2])
        first.connect.assert_called_once_with(v4[-1])
        second.connect.assert_called_once_with(v6[-1])
        for client in (first, second):
            client.settimeout.assert_called_once_with(15)
            client.close.assert_called_once_with()

    def test_ipv6_can_succeed_after_ipv4_failure(self):
        addresses = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
                     (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        first, second = Mock(), Mock()
        first.connect.side_effect = TimeoutError()
        with patch("socket.getaddrinfo", return_value=addresses), patch("socket.socket", side_effect=[first, second]):
            client = update_fuel.connect_with_diagnostics(("example.com", 443), 15, None)
        self.assertIs(client, second)
        second.connect.assert_called_once_with(addresses[0][-1])
        first.close.assert_called_once_with()
        second.close.assert_not_called()

    def test_failure_preserves_prices_and_checked_date_then_recovers(self):
        self.write_existing()
        with patch.object(update_fuel, "china_today", return_value="2026-10-29"):
            self.run_update(None)
        with patch.object(update_fuel, "china_today", return_value="2026-10-30"):
            self.assertEqual(0, update_fuel.record_failure(self.output, update_fuel.NetworkError("timeout")))
            data = update_fuel.load_current(self.output)
            self.assertEqual("2026-10-29", data["checked_at"])
            self.assertEqual("degraded", data["official_status"])
            self.assertEqual([7.2, 7.8, 9.9, 6.9], update_fuel.current_prices(data))
            self.run_update(None)
            self.assertEqual("ok", update_fuel.load_current(self.output)["official_status"])

    def test_long_outage_escalates_by_check_age_not_price_age(self):
        self.write_existing()
        with patch.object(update_fuel, "china_today", return_value="2026-10-26"):
            self.run_update(None)
        with patch.object(update_fuel, "china_today", return_value="2026-10-30"):
            self.assertEqual(1, update_fuel.record_failure(self.output, update_fuel.NetworkError()))
            self.assertEqual("stale", update_fuel.load_current(self.output)["official_status"])

    def test_atomic_replace_failure_keeps_original_snapshot(self):
        self.write_existing()
        before = self.output.read_bytes()
        with patch.object(update_fuel.os, "replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.run_update(None)
        self.assertEqual(before, self.output.read_bytes())

    def test_old_index_cannot_roll_back_published_prices(self):
        self.write_existing()
        data = update_fuel.load_current(self.output)
        data["updated_at"] = "2026-10-29"
        self.output.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "拒绝回滚"):
            self.run_update(None)

    def test_only_unchanged_notices_reverify_previous_official_article(self):
        data = data_matching_0924()
        self.output.write_text(json.dumps(data), encoding="utf-8")
        index = '<a href="/spjg/content/unchanged">2026年10月15日成品油价格不作调整</a>'
        with patch.object(update_fuel, "fetch_page", side_effect=[index, ADJUSTMENT_ARTICLE]) as fetch, patch.object(update_fuel, "fetch_reference_prices", return_value=None):
            self.assertTrue(update_fuel.update_file(self.output, "index", "reference"))
            self.assertEqual(data["source_url"], fetch.call_args_list[1].args[0])

    def test_parse_failure_marks_health_but_keeps_snapshot(self):
        self.write_existing()
        self.run_update(None)
        checked = update_fuel.load_current(self.output)["checked_at"]
        self.assertEqual(1, update_fuel.record_failure(self.output, ValueError("layout changed")))
        data = update_fuel.load_current(self.output)
        self.assertEqual(checked, data["checked_at"])
        self.assertEqual("degraded", data["official_status"])


NATIONAL_UNCHANGED = '<a href="./202610/no.html" title="2026年10月15日国内成品油价格不作调整"></a>'
NATIONAL_ADJUSTED = '<a href="./202610/new.html" title="2026年10月29日国内成品油价格调整">2026年10月29日国内…</a>'
NATIONAL_URL = "https://www.ndrc.gov.cn/xwdt/xwfb/202610/new.html"
NEW_REFERENCE = ("2026-10-29", [8.91, 9.65, 11.65, 8.60])
PROVINCIAL_ADJUSTED = '<a href="/new">2026年10月29日24时起成品油价格调整</a>'
NEXT_ADJUSTED = '<a href="/next">2026年11月12日国内成品油价格调整</a>'
NEXT_REFERENCE = ("2026-11-12", [8.72, 9.49, 11.52, 8.44])


class NationalRecoveryTests(unittest.TestCase):
    def setUp(self):
        UpdateFuelTests.setUp(self)
        self.addCleanup(self.temp_dir.cleanup)
        self.today = self.enterContext(patch.object(update_fuel, "china_today", return_value="2026-10-30"))
        self.fetch = self.enterContext(patch.object(update_fuel, "fetch_page"))
        self.reference = self.enterContext(patch.object(update_fuel, "fetch_reference_prices", return_value=NEW_REFERENCE))
        self.baseline = data_matching_0924()
        self.baseline.update(official_status="stale", checked_at="2026-10-26",
                             last_attempt_at="2026-10-29", update_message="核对失败")
        update_fuel.save_snapshot(self.output, self.baseline)

    def update(self, index, *, article_failure=False):
        pages = [REAL_INDEX] if article_failure else []
        self.fetch.side_effect = pages + [update_fuel.NetworkError("province timeout"), index]
        update_fuel.update_file(self.output, update_fuel.OFFICIAL_INDEX_URL,
                                update_fuel.REFERENCE_URL, update_fuel.NATIONAL_INDEX_URL)
        return update_fuel.load_current(self.output)

    def run_cli(self, pages, *args):
        self.fetch.side_effect = pages
        with patch("sys.argv", ["update_fuel.py", "--output", str(self.output), *args]):
            return update_fuel.main()

    def test_national_titles_dates_domains_and_order(self):
        index = NATIONAL_UNCHANGED + NATIONAL_ADJUSTED + """
        <a href="https://www.ndrc.gov.cn.fake.example/">2026年11月6日国内成品油价格调整</a>
        <a href="/other">2026年11月5日其他价格调整</a>
        <a href="/missing">国内成品油价格调整</a>
        <a href="/old"><span>2026年9月24日</span>国内成品油价格调整</a>"""
        notices = update_fuel.find_national_notices(index)
        self.assertEqual([(n.date, n.adjusted) for n in notices],
                         [("2026-10-29", True), ("2026-10-15", False), ("2026-09-24", True)])
        self.assertEqual(NATIONAL_URL, notices[0].url)

    def test_no_change_refreshes_provincial_snapshot_and_resyncs_98(self):
        self.reference.return_value = update_fuel.parse_reference_prices(REFERENCE_NEW)
        data = self.update(NATIONAL_UNCHANGED)
        self.assertEqual("ok", data["official_status"])
        self.assertEqual("2026-10-30", data["checked_at"])
        self.assertEqual(self.baseline["source_url"], data["source_url"])
        self.assertEqual("2026-09-24", data["updated_at"])
        self.assertEqual([8.63, 9.35, 11.35, 8.31], update_fuel.current_prices(data))
        self.assertEqual("synced", data["reference_state"])
        self.assertEqual("2026-10-15", data["latest_notice"]["date"])
        self.assertFalse(data["latest_notice"]["adjusted"])
        self.assertNotIn("last_attempt_at", data)
        self.assertNotIn("update_message", data)

    def test_article_timeout_same_adjustment_preserves_newer_notice_and_unmatched_98(self):
        self.baseline["latest_notice"] = {"date": "2026-10-16", "adjusted": False}
        update_fuel.save_snapshot(self.output, self.baseline)
        data = self.update('<a href="/same">2026年9月24日国内成品油价格调整</a>', article_failure=True)
        self.assertEqual("ok", data["official_status"])
        self.assertEqual(self.baseline["items"], data["items"])
        self.assertEqual("retained", data["reference_state"])
        self.assertEqual(self.baseline["latest_notice"], data["latest_notice"])

    def test_national_adjustment_waits_until_next_day(self):
        self.today.return_value = "2026-10-29"
        data = self.update(NATIONAL_ADJUSTED)
        self.assertEqual("ok", data["official_status"])
        self.assertEqual(self.baseline["items"], data["items"])
        self.assertEqual("2026-09-24", data["updated_at"])
        self.assertEqual("2026-10-29", data["latest_notice"]["date"])
        self.assertTrue(data["latest_notice"]["adjusted"])
        self.today.return_value = "2026-10-30"
        self.assertEqual("fallback", self.update(NATIONAL_ADJUSTED)["official_status"])

    def assert_failed_check(self, pages, previous):
        with patch.object(update_fuel, "record_failure", wraps=update_fuel.record_failure) as record:
            self.run_cli(pages)
        record.assert_called_once()
        self.assertIsInstance(record.call_args.args[1], update_fuel.NetworkError)
        data = update_fuel.load_current(self.output)
        self.assertIn(data["official_status"], ("degraded", "stale"))
        for field in ("checked_at", "updated_at", "items"):
            self.assertEqual(previous[field], data[field])

    def test_yesterdays_pending_notice_blocks_lagging_national_list(self):
        self.today.return_value = "2026-10-29"
        pending = self.update(NATIONAL_ADJUSTED)
        self.today.return_value = "2026-10-30"
        self.reference.reset_mock()
        self.assert_failed_check([update_fuel.NetworkError("timeout"), NATIONAL_UNCHANGED], pending)
        self.reference.assert_not_called()

    def test_provincial_article_timeout_cannot_hide_effective_adjustment(self):
        for title in ("2026年10月29日24时起", "2026年10月30日"):
            with self.subTest(title=title):
                index = f'<a href="/new">{title}成品油价格调整</a>'
                self.assert_failed_check([index, update_fuel.NetworkError("timeout"), NATIONAL_UNCHANGED],
                                         self.baseline)
        self.reference.assert_not_called()

    def test_known_provincial_adjustment_survives_next_index_outage(self):
        self.assert_failed_check([PROVINCIAL_ADJUSTED, update_fuel.NetworkError("article"), NATIONAL_UNCHANGED],
                                 self.baseline)
        failed = update_fuel.load_current(self.output)
        self.assertEqual("2026-10-29", failed["latest_notice"]["date"])
        self.assert_failed_check([update_fuel.NetworkError("index"), NATIONAL_UNCHANGED], failed)
        self.reference.assert_not_called()

    def test_today_provincial_notice_without_midnight_is_already_effective(self):
        notice = {"date": "2026-10-30", "adjusted": True, "url": "https://drc.gd.gov.cn/new",
                  "title": "2026年10月30日成品油价格调整"}
        previous = {**self.baseline, "latest_notice": notice}
        update_fuel.save_snapshot(self.output, previous)
        self.assert_failed_check([update_fuel.NetworkError("index"), NATIONAL_ADJUSTED], previous)
        self.reference.assert_not_called()

    def test_provincial_list_cannot_reverify_old_prices_after_known_adjustment(self):
        self.today.return_value = "2026-10-29"
        pending = self.update(NATIONAL_ADJUSTED)
        self.today.return_value = "2026-10-30"
        self.assert_failed_check([REAL_INDEX, NATIONAL_UNCHANGED], pending)

    def test_national_adjustment_must_cover_latest_known_round(self):
        self.today.return_value = "2026-11-13"
        index = '<a href="/new">2026年11月12日24时起成品油价格调整</a>'
        self.assert_failed_check([index, update_fuel.NetworkError("timeout"), NATIONAL_ADJUSTED], self.baseline)
        self.reference.assert_not_called()
        self.reference.return_value = NEXT_REFERENCE
        self.assertEqual(0, self.run_cli([index, update_fuel.NetworkError("timeout"), NEXT_ADJUSTED]))
        data = update_fuel.load_current(self.output)
        self.assertEqual("fallback", data["official_status"])
        self.assertEqual("2026-11-12", data["updated_at"])
        self.assertEqual("https://drc.gd.gov.cn/new", data["latest_notice"]["url"])

    def test_same_day_adjustment_takes_precedence_over_no_change(self):
        data = self.update(NATIONAL_UNCHANGED.replace("15日", "29日") + NATIONAL_ADJUSTED)
        self.assertTrue(data["latest_notice"]["adjusted"])

    def test_later_notice_survives_new_and_repeated_fallback_and_provincial_recovery(self):
        later = {"date": "2026-10-30", "adjusted": False}
        update_fuel.save_snapshot(self.output, {**self.baseline, "latest_notice": later})
        for _ in range(2):
            self.assertEqual(later, self.update(NATIONAL_ADJUSTED)["latest_notice"])
        self.assertEqual(0, self.run_cli([PROVINCIAL_ADJUSTED, ADJUSTMENT_ARTICLE]))
        self.assertEqual(later, update_fuel.load_current(self.output)["latest_notice"])

    def test_effective_adjustment_publishes_labelled_four_price_reference(self):
        data = self.update(NATIONAL_ADJUSTED + NATIONAL_UNCHANGED.replace("15日", "30日"))
        self.assertEqual("fallback", data["official_status"])
        self.assertEqual("2026-10-29", data["updated_at"])
        self.assertEqual("2026-10-30", data["checked_at"])
        self.assertEqual(NEW_REFERENCE[1], update_fuel.current_prices(data))
        self.assertEqual("省发改委暂不可达，以下为广州第三方参考价", data["update_message"])
        self.assertEqual("省发改委暂不可达，以下暂采用广州第三方参考价", data["price_type"])
        self.assertEqual("国家发改委调价公告；价格暂取广州第三方参考源（省发改委暂不可达）", data["source"])
        self.assertEqual(NATIONAL_URL, data["source_url"])
        self.assertEqual(update_fuel.REFERENCE_URL, data["reference_source_url"])
        self.assertEqual(NEW_REFERENCE[0], data["reference_updated_at"])
        self.assertEqual("synced", data["reference_state"])
        self.assertEqual("第三方参考价已与国家发改委本轮调价同步", data["reference_status"])
        self.assertEqual("2026-10-30", data["latest_notice"]["date"])
        self.assertFalse(data["latest_notice"]["adjusted"])
        self.assertNotIn("last_attempt_at", data)

    def test_same_round_rechecks_reference_without_replacing_prices_or_promoting_to_official(self):
        previous = self.update(NATIONAL_ADJUSTED)
        self.today.return_value = "2026-10-31"
        self.reference.return_value = ("2026-10-31", [8.92, 9.66, 11.66, 8.61])
        data = self.update(NATIONAL_ADJUSTED)
        self.assertEqual("fallback", data["official_status"])
        self.assertEqual("2026-10-31", data["checked_at"])
        self.assertEqual(previous["items"], data["items"])
        self.assertEqual(previous["reference_updated_at"], data["reference_updated_at"])
        with self.assertRaisesRegex(update_fuel.NetworkError, "基线"):
            self.update(NATIONAL_UNCHANGED.replace("15日", "30日"))

    def test_same_round_keeps_prices_until_pending_adjustment_takes_effect(self):
        previous = self.update(NATIONAL_ADJUSTED)
        self.today.return_value = "2026-11-12"
        self.reference.return_value = NEXT_REFERENCE
        index = NEXT_ADJUSTED + NATIONAL_ADJUSTED
        pending = self.update(index)
        self.assertEqual("2026-11-12", pending["checked_at"])
        self.assertEqual("2026-11-12", pending["latest_notice"]["date"])
        for field in ("official_status", "updated_at", "items", "reference_updated_at"):
            self.assertEqual(previous[field], pending[field])
        self.today.return_value = "2026-11-13"
        effective = self.update(index)
        self.assertEqual("2026-11-12", effective["updated_at"])
        self.assertEqual(NEXT_REFERENCE[1], update_fuel.current_prices(effective))

    def test_first_fallback_cannot_use_pending_prices_for_an_earlier_round(self):
        self.today.return_value = "2026-11-12"
        self.reference.return_value = NEXT_REFERENCE
        self.assert_failed_check([update_fuel.NetworkError("timeout"), NEXT_ADJUSTED + NATIONAL_ADJUSTED],
                                 self.baseline)
        self.reference.return_value = NEW_REFERENCE
        data = self.update(NEXT_ADJUSTED + NATIONAL_ADJUSTED)
        self.assertEqual("2026-10-29", data["updated_at"])
        self.assertEqual(NEW_REFERENCE[1], update_fuel.current_prices(data))

    def test_provincial_recovery_overwrites_same_round_fallback(self):
        self.update(NATIONAL_ADJUSTED)
        index = '<a href="/new">2026年10月29日24时起成品油价格调整</a>'
        self.assertEqual(0, self.run_cli([index, ADJUSTMENT_ARTICLE]))
        data = update_fuel.load_current(self.output)
        self.assertEqual("ok", data["official_status"])
        self.assertEqual("https://drc.gd.gov.cn/new", data["source_url"])
        self.assertEqual([8.63, 9.35, 11.65, 8.31], update_fuel.current_prices(data))
        self.assertNotIn("update_message", data)

    def test_same_round_recovery_after_failed_reference_check_stays_fallback(self):
        previous = self.update(NATIONAL_ADJUSTED)
        self.today.return_value = "2026-10-31"
        self.reference.return_value = None
        self.assertEqual(0, self.run_cli([update_fuel.NetworkError("timeout"), NATIONAL_ADJUSTED]))
        failed = update_fuel.load_current(self.output)
        self.assertEqual("degraded", failed["official_status"])
        self.assertEqual(previous["checked_at"], failed["checked_at"])
        self.assertEqual(previous["items"], failed["items"])
        self.reference.return_value = NEW_REFERENCE
        recovered = self.update(NATIONAL_ADJUSTED)
        self.assertEqual("fallback", recovered["official_status"])
        self.assertEqual("2026-10-31", recovered["checked_at"])
        self.assertNotIn("last_attempt_at", recovered)

    def test_bad_reference_after_adjustment_retains_last_check_and_prices(self):
        for reference in (None, ("2026-10-28", NEW_REFERENCE[1]), ("2026-10-31", NEW_REFERENCE[1]),
                          ("2026-10-29", [8.91, 9.65, 8.6]), ("2026-10-29", [8.91, 9.65, 8.0, 8.6])):
            with self.subTest(reference=reference):
                self.reference.return_value = reference
                self.assertEqual(1, self.run_cli([update_fuel.NetworkError("timeout"), NATIONAL_ADJUSTED]))
                data = update_fuel.load_current(self.output)
                self.assertEqual("stale", data["official_status"])
                self.assertEqual(self.baseline["checked_at"], data["checked_at"])
                self.assertEqual(self.baseline["items"], data["items"])

    def test_conflicting_provincial_prices_never_trigger_national_lookup(self):
        conflict = ADJUSTMENT_ARTICLE + "<tr><td>92号汽油</td><td>9.1</td></tr>"
        self.fetch.side_effect = [REAL_INDEX, conflict]
        with self.assertRaisesRegex(ValueError, "冲突"):
            update_fuel.update_file(self.output, update_fuel.OFFICIAL_INDEX_URL,
                                    update_fuel.REFERENCE_URL, update_fuel.NATIONAL_INDEX_URL)
        self.assertEqual(2, self.fetch.call_count)
        self.reference.assert_not_called()

    def test_both_networks_down_preserve_provincial_error_and_record_failure(self):
        errors = [update_fuel.NetworkError("province timeout"), update_fuel.NetworkError("national timeout")]
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(1, self.run_cli(errors))
        self.assertIn("province timeout；国家发改委兜底失败：national timeout", stderr.getvalue())
        self.assertEqual(update_fuel.NATIONAL_INDEX_URL, self.fetch.call_args.args[0])
        data = update_fuel.load_current(self.output)
        self.assertEqual("stale", data["official_status"])
        self.assertEqual("2026-10-30", data["last_attempt_at"])
        self.assertEqual("2026-10-26", data["checked_at"])

    def test_disabled_national_index_skips_fallback(self):
        self.assertEqual(1, self.run_cli([update_fuel.NetworkError("timeout")], "--national-index", ""))
        self.assertEqual(1, self.fetch.call_count)

    def test_unrelated_index_timeout_cannot_trigger_national_fallback(self):
        self.assertEqual(1, self.run_cli([update_fuel.NetworkError("timeout")],
                                         "--official-index", "https://other.example/"))
        self.assertEqual(1, self.fetch.call_count)

    def test_full_provincial_text_keeps_midnight_even_with_shorter_title(self):
        index = '<a href="/new" title="2026年10月30日成品油价格调整">2026年10月30日24时起成品油价格调整</a>'
        self.assertEqual("2026-09-24", update_fuel.find_latest_official_article(index + REAL_INDEX)[1])

    def test_midnight_in_title_overrides_complete_or_truncated_link_text(self):
        full = "2026年10月30日24 时起成品油价格调整"
        short = "2026年10月30日成品油价格调整"
        for text, title in ((short, full), (short + "…", full), (short, "24时起")):
            with self.subTest(text=text, title=title):
                index = f'<a href="/new" title="{title}">{text}</a>' + REAL_INDEX
                self.today.return_value = "2026-10-30"
                self.assertEqual("2026-09-24", update_fuel.find_latest_official_article(index)[1])
                self.today.return_value = "2026-10-31"
                self.assertEqual("2026-10-30", update_fuel.find_latest_official_article(index)[1])

    def test_no_change_requires_recent_notice_and_valid_provincial_baseline(self):
        for index, change in [
            ("<html></html>", {}),
            ('<a href="/old">2026年9月1日国内成品油价格不作调整</a>', {}),
            (NATIONAL_UNCHANGED, {"source_url": "https://drc.gd.gov.cn.example/"}),
            (NATIONAL_UNCHANGED, {"updated_at": "2026-02-30"}),
            (NATIONAL_UNCHANGED, {"items": []}),
            (NATIONAL_UNCHANGED, {"items": self.baseline["items"] + [{"name": "92#", "price": 8.7}]}),
        ]:
            with self.subTest(index=index, change=change):
                update_fuel.save_snapshot(self.output, {**self.baseline, **change})
                with self.assertRaisesRegex(update_fuel.NetworkError, "province timeout.*兜底失败"):
                    self.update(index)
        self.reference.assert_not_called()

    def test_duplicate_url_preserves_midnight_effective_time(self):
        index = (
            '<a href="/new" title="2026年10月29日24时起成品油价格调整">调价通知</a>'
            '<a href="/new">2026年10月29日成品油价格调整</a>'
            + REAL_INDEX
        )
        self.today.return_value = "2026-10-29"
        self.assertEqual("2026-09-24", update_fuel.find_latest_official_article(index)[1])
        self.today.return_value = "2026-10-30"
        self.assertEqual("2026-10-29", update_fuel.find_latest_official_article(index)[1])

    def test_known_national_adjustment_survives_reference_failure(self):
        self.reference.return_value = None
        self.assert_failed_check([update_fuel.NetworkError("timeout"), NATIONAL_ADJUSTED], self.baseline)
        failed = update_fuel.load_current(self.output)
        self.assertEqual("2026-10-29", failed["latest_notice"]["date"])
        self.assertTrue(failed["latest_notice"]["adjusted"])
        self.assert_failed_check([update_fuel.NetworkError("timeout"), NATIONAL_UNCHANGED], failed)

    def test_known_provincial_adjustment_survives_article_404(self):
        err404 = HTTPError("https://drc.gd.gov.cn/new", 404, "Not Found", {}, io.BytesIO(b""))
        code = self.run_cli([PROVINCIAL_ADJUSTED, err404])
        self.assertEqual(1, code)
        failed = update_fuel.load_current(self.output)
        self.assertEqual("2026-10-29", failed["latest_notice"]["date"])
        self.assertTrue(failed["latest_notice"]["adjusted"])
        self.assert_failed_check([update_fuel.NetworkError("timeout"), NATIONAL_UNCHANGED], failed)


if __name__ == "__main__":
    unittest.main()
