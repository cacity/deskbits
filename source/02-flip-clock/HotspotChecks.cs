using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.Serialization.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
namespace DesktopFlipClock
{
    public static class HotspotChecks
    {
        public static void Run(string path)
        {
            var report = new List<string>();
            Action<bool, string> check = delegate(bool ok, string name) { if (!ok) throw new Exception("Hotspot check failed: " + name); report.Add("PASS " + name); };
            check(HotspotStore.DirectoryPath == Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "data", "hotspots"), "default feed is anchored beside executable, not current directory or user profile");
            check(HotspotTopics.All.Count >= 60 && HotspotTopics.Ids.Distinct().Count() == HotspotTopics.All.Count && HotspotTopics.All.All(t => !string.IsNullOrWhiteSpace(t.Query)), "shared catalog has sixty unique searchable directions");
            check(HotspotTopics.Valid(new[] { "ai" }) && HotspotTopics.Valid(HotspotTopics.Ids), "one through all directions accepted");
            check(!HotspotTopics.Valid(new string[0]) && HotspotTopics.Valid(new[] { "ai", "tech", "openai", "minimax", "qwen" }), "empty rejected and broad mixed selections accepted");
            check(!HotspotTopics.Valid(new[] { "ai", "ai" }) && !HotspotTopics.Valid(new[] { "unknown" }), "duplicate and unknown directions rejected");
            check(HotspotStore.SafeUrl("https://x.com/research/status/2117000000000000000"), "direct public X source accepted");
            check(!HotspotStore.SafeUrl("javascript:alert(1)") && !HotspotStore.SafeUrl("https://x.com.evil.com/user/status/123") && !HotspotStore.SafeUrl("https://example.com"), "non-X and executable links rejected");
            check(!HotspotStore.SafeUrl("https://x.com/compose/post") && !HotspotStore.SafeUrl("https://user@x.com/user/status/123"), "side-effect routes and credential-bearing URLs rejected");
            HotspotBatch batch = HotspotPanel.Example(); DateTimeOffset now = DateTimeOffset.Parse(batch.GeneratedAt);
            check(HotspotStore.Select(batch, HotspotTopics.Defaults(), now).Count == 10, "ten items render");
            check(HotspotStore.Select(batch, new[] { "science" }, now).All(i => i.Category == "science"), "current interests filter existing feed");
            batch.Items.Add(batch.Items[0]);
            check(HotspotStore.Select(batch, HotspotTopics.Defaults(), now).Count == 10, "feed limited to ten rows");
            batch.Items[0].PublishedAt = now.AddHours(-49).ToString("o");
            check(!HotspotStore.Select(batch, HotspotTopics.Defaults(), now).Any(i => i.Id == batch.Items[0].Id), "posts older than 48 hours excluded");
            batch.Items[1].PublishedAt = now.AddHours(1).ToString("o");
            check(!HotspotStore.Select(batch, HotspotTopics.Defaults(), now).Any(i => i.Id == batch.Items[1].Id), "future posts excluded");
            batch.GeneratedAt = now.AddHours(1).ToString("o");
            check(HotspotStore.Select(batch, HotspotTopics.Defaults(), now).Count == 0, "future batch rejected");
            string config = Path.Combine(Path.GetTempPath(), "FlipClock-hotspot-check-" + Guid.NewGuid().ToString("N") + ".json");
            try
            {
                File.WriteAllText(config, "{\"Width\":960,\"AgendaDays\":2}");
                Preferences prefs = Preferences.Load(config);
                check(!prefs.HotspotsEnabled && prefs.HotspotDirections.SequenceEqual(HotspotTopics.Defaults()) && prefs.AgendaDays == 3, "public defaults keep external feed opt-in");
                prefs.HotspotDirections = new List<string> { "coding", "space", "openai", "minimax", "qwen" }; prefs.Save(config);
                check(Preferences.Load(config).HotspotDirections.SequenceEqual(prefs.HotspotDirections), "expanded mixed directions persist");
            }
            finally { if (File.Exists(config)) File.Delete(config); }
            string directory = Path.Combine(Path.GetTempPath(), "FlipClock-polling-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(directory);
            var panel = new HotspotPanel(new Preferences(), delegate { }, directory);
            try
            {
                panel.Start();
                check(panel.VisibleCount == 0, "live panel starts with an absent feed");
                var live = HotspotPanel.Example();
                live.GeneratedAt = DateTimeOffset.Now.ToString("o");
                foreach (var item in live.Items) item.PublishedAt = DateTimeOffset.Now.AddMinutes(-5).ToString("o");
                string feed = Path.Combine(directory, "latest.json");
                WriteFeed(feed, live);
                var frame = new DispatcherFrame();
                var wait = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(10300) };
                wait.Tick += delegate { wait.Stop(); frame.Continue = false; };
                wait.Start(); Dispatcher.PushFrame(frame);
                check(panel.VisibleCount == 10 && FindText(panel, live.Items[0].Title), "dispatcher polling renders a feed published after startup");
                live.Items[0].Title = "同批次内容修正已显示"; WriteFeed(feed, live); panel.Refresh();
                check(FindText(panel, live.Items[0].Title), "atomic content replacement refreshes without changing generation time");
                File.WriteAllText(feed, "{invalid"); panel.Refresh();
                check(panel.LastReadError != null && panel.VisibleCount == 10, "read failure reports an error and retains displayed rows");
                WriteFeed(feed, live); panel.Refresh();
                check(panel.LastReadError == null && panel.VisibleCount == 10, "same valid batch recovers after a failed read");
                File.Delete(feed); panel.Refresh();
                check(panel.LastReadError != null && panel.VisibleCount == 10, "temporarily missing feed retains visible results and retries");
                WriteFeed(feed, live); panel.Refresh();
                check(panel.LastReadError == null && panel.VisibleCount == 10, "recreated feed recovers without restarting the panel");
                using (var locked = File.Open(feed, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                {
                    panel.Refresh();
                    check(panel.LastReadError != null && panel.VisibleCount == 10, "inaccessible feed is an error rather than mistaken for an absent first batch");
                }
                panel.Refresh();
                check(panel.LastReadError == null && panel.VisibleCount == 10, "released file lock recovers automatically");
            }
            finally { panel.Stop(); foreach (string file in Directory.GetFiles(directory)) File.Delete(file); Directory.Delete(directory); }
            File.WriteAllLines(path, report.Concat(new[] { "Total: " + report.Count }));
        }
        static void WriteFeed(string path, HotspotBatch batch)
        {
            string temporary = path + ".tmp";
            using (var file = File.Create(temporary)) new DataContractJsonSerializer(typeof(HotspotBatch)).WriteObject(file, batch);
            if (File.Exists(path)) File.Replace(temporary, path, null); else File.Move(temporary, path);
        }
        static bool FindText(DependencyObject element, string text)
        {
            var block = element as TextBlock;
            if (block != null && block.Text == text) return true;
            foreach (object child in LogicalTreeHelper.GetChildren(element))
            {
                var dependency = child as DependencyObject;
                if (dependency != null && FindText(dependency, text)) return true;
            }
            return false;
        }
    }
}
