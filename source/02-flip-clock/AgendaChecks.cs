using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Windows;
using System.Windows.Controls;

namespace DesktopFlipClock
{
    public static class AgendaChecks
    {
        public static void Run(string report)
        {
            var passed = new List<string>();
            Action<bool, string> check = delegate(bool ok, string name) { if (!ok) throw new Exception("Agenda check failed: " + name); passed.Add("PASS " + name); };
            string source = "- [ ] Undated task\r\n# 2026年11月2日 星期一\r\n- [ ] Previous day\r\n# 2026年11月3日 星期二\r\n- [ ] 14:00 Afternoon\r\n- [X] Completed\r\n- [ ] \r\n- [ ] 09：30 Morning\r\n## Notes\r\n* [ ] [[Note|Alias]]\r\n```md\r\n# 2026年11月4日\r\n- [ ] Code sample must be ignored\r\n```\r\n# 2026年11月4日 星期三\r\n- [ ] Tomorrow\r\n# General notes\r\n- [ ] Not a dated task\r\n";
            var parsed = AgendaReader.Parse(source, "example.md");
            DateTime today = new DateTime(2026, 11, 3);
            check(parsed[today].Tasks.Count == 4, "ignores blank tasks and undated content; preserves nested sections");
            check(parsed[today].Tasks.Count(x => x.Completed) == 1, "completed tasks retain their status");
            check(parsed[today].Tasks.Single(x => x.Text == "Morning").SortMinute == 570, "Chinese colon and scheduled time parse");
            check(parsed[today].Tasks.Any(x => x.Text == "Alias"), "Obsidian link labels remain readable");
            check(parsed[today.AddDays(1)].Tasks.Count == 1, "fenced examples and unrelated top-level sections excluded");
            var bare = AgendaReader.Parse("2026年11月3日 星期二\n- [ ] Bare date\n~~~\n- [ ] Not task\n~~~\n# 2026年11月31日\n- [ ] Invalid date\n", "sample.md");
            check(bare[today].Tasks.Count == 1, "bare date headings, tilde fences and invalid dates handled");
            string directory = Path.Combine(Path.GetTempPath(), "FlipClock-agenda-fixtures-" + Guid.NewGuid().ToString("N"));
            try
            {
                string records = Path.Combine(directory, "records");
                Directory.CreateDirectory(Path.Combine(records, "2026")); Directory.CreateDirectory(Path.Combine(records, "2027"));
                string november = AgendaReader.MonthPath(records, today);
                File.WriteAllText(november, source, new UTF8Encoding(false));
                var read = AgendaReader.Read(directory, "records", today, 3);
                check(read.Error == null && read.Days.Select(d => d.Date).SequenceEqual(new[] { today.AddDays(-1), today, today.AddDays(1) }), "three days are yesterday today and tomorrow");
                check(read.Days[0].Tasks.Single().Text == "Previous day" && !read.Days[1].Tasks.Any(x => x.Text == "Previous day"), "past tasks stay on their own date rather than roll into today");
                var one = AgendaReader.Read(directory, "records", today, 1);
                check(one.Days.Count == 1 && one.Days.Single().Date == today && one.Days.Single().Tasks.Count == 4, "one day includes today only");
                var five = AgendaReader.Read(directory, "records", today, 5);
                check(five.Days.Select(d => d.Date).SequenceEqual(Enumerable.Range(-2, 5).Select(n => today.AddDays(n))) && !five.Days[0].HasEntry && !five.Days[4].HasEntry, "five days center today and preserve empty edge dates");
                check(Enumerable.Range(-2, 5).Select(n => AgendaReader.DayName(today.AddDays(n), today)).SequenceEqual(new[] { "前天", "昨天", "今天", "明天", "后天" }), "all five relative day labels are correct");
                File.WriteAllText(AgendaReader.MonthPath(records, new DateTime(2026, 12, 31)), "# 2026年12月31日\n- [ ] Year end\n");
                File.WriteAllText(AgendaReader.MonthPath(records, new DateTime(2027, 1, 1)), "# 2027年1月1日\n- [ ] New year\n# 2027年1月2日\n- [ ] Next day\n");
                var crossYear = AgendaReader.Read(directory, "records", new DateTime(2026, 12, 31), 3);
                check(crossYear.Error == null && crossYear.Days[1].Tasks.Single().Text == "Year end" && crossYear.Days[2].Tasks.Single().Text == "New year" && crossYear.Days[2].Date.Year == 2027, "centered three-day range crosses forward into new year");
                var january = AgendaReader.Read(directory, "records", new DateTime(2027, 1, 1), 5);
                check(january.Days[1].Tasks.Single().Text == "Year end" && january.Days[2].Tasks.Single().Text == "New year" && january.Days[3].Tasks.Single().Text == "Next day" && january.Days[0].Date == new DateTime(2026, 12, 30) && january.Days[4].Date == new DateTime(2027, 1, 3), "five-day range reads previous year and next month files");
                check(AgendaReader.Dates(new DateTime(2028, 3, 1), 3).First() == new DateTime(2028, 2, 29), "centered range includes leap day across month boundary");
                check(AgendaReader.Dates(today.AddDays(1), 3).SequenceEqual(AgendaReader.Dates(today, 3).Select(d => d.AddDays(1))), "range advances as a whole after midnight");
                var absent = AgendaReader.Read(directory, "records", new DateTime(2026, 8, 1), 1);
                check(absent.Error == null && absent.Days.Count == 1 && !absent.Days[0].HasEntry, "missing month is distinct from source error");
                check(AgendaReader.Read(directory, "missing", today, 1).Error != null, "missing source directory is an error, not no schedules");
                File.AppendAllText(november, "# 2026年11月5日\n- [ ] Saved later\n");
                check(AgendaReader.Read(directory, "records", today, 5).Days[4].Tasks.Single().Text == "Saved later", "subsequent reads pick up saved Obsidian changes");
                check(File.ReadAllText(november).EndsWith("- [ ] Saved later\n"), "reader leaves original Markdown unchanged");
                bool blocked = false;
                try { AgendaReader.ResolveFolder(directory, "..\\outside"); } catch (ArgumentException) { blocked = true; }
                check(blocked, "schedule source stays within chosen vault");
                check(Uri.UnescapeDataString(AgendaReader.OpenUri(november).Substring("obsidian://open?path=".Length)) == Path.GetFullPath(november), "source note URI encodes absolute path");
                string oldConfig = Path.Combine(directory, "legacy.json");
                File.WriteAllText(oldConfig, "{\"Width\":960,\"Height\":440,\"Seconds\":true,\"Quote\":\"Existing quote\"}");
                Preferences migrated = Preferences.Load(oldConfig);
                check(!migrated.AgendaEnabled && migrated.AgendaDays == 1 && migrated.AgendaLayout == "auto" && migrated.Quote == "Existing quote", "public defaults keep agenda opt-in without losing previous values");
                File.WriteAllText(oldConfig, "{\"AgendaDays\":2,\"AgendaLayout\":\"bottom\"}");
                check(Preferences.Load(oldConfig).AgendaDays == 3 && Preferences.Load(oldConfig).AgendaLayout == "bottom", "old two-day choice migrates to centered three-day view");
                migrated.AgendaDays = 5; migrated.AgendaLayout = "bottom"; migrated.Save(oldConfig);
                Preferences next = Preferences.Load(oldConfig);
                check(next.AgendaDays == 5 && next.AgendaLayout == "bottom", "five-day range and layout persist");
            }
            finally { if (Directory.Exists(directory)) Directory.Delete(directory, true); }
            var layoutData = new AgendaResult();
            foreach (DateTime date in AgendaReader.Dates(today, 5))
            {
                var day = new AgendaDay { Date = date, HasEntry = true };
                for (int i = 0; i < 25; i++) day.Tasks.Add(new AgendaTask { Date = date, Text = "Long task for wrapping and independent scroll " + i, Time = "09:30" });
                layoutData.Days.Add(day);
            }
            var panel = new AgendaPanel(new Preferences { AgendaDays = 5 }, delegate { }, delegate { });
            panel.Preview(layoutData, today, true);
            panel.Measure(new Size(940, 240)); panel.Arrange(new Rect(0, 0, 940, 240)); panel.UpdateLayout();
            check(panel.DayLayout.ColumnDefinitions.Count == 5 && panel.DayLayout.RowDefinitions.Count == 1 && panel.AllDateHeadersInView, "all five date headers fit in short desktop panel without range scrolling");
            var groups = panel.DayLayout.Children.Cast<Grid>().ToList();
            var scrolls = groups.Select(g => g.Children.OfType<ScrollViewer>().Single()).ToList();
            check(scrolls.All(s => s.ViewportHeight > 20 && s.ScrollableHeight > 0), "each day has a bounded independently scrollable task viewport");
            scrolls[0].ScrollToEnd(); panel.UpdateLayout();
            check(panel.AllDateHeadersInView && scrolls[0].VerticalOffset > 0 && scrolls.Skip(1).All(s => s.VerticalOffset == 0), "scrolling one day keeps today and other date headers visible");
            panel.Measure(new Size(460, 360)); panel.Arrange(new Rect(0, 0, 460, 360)); panel.UpdateLayout();
            check(panel.DayLayout.ColumnDefinitions.Count == 2 && panel.DayLayout.RowDefinitions.Count == 3 && panel.AllDateHeadersInView, "narrow five-day view keeps all headers in a bounded two-column grid");
            File.WriteAllLines(report, passed.Concat(new[] { "Total: " + passed.Count }));
        }
    }
}
