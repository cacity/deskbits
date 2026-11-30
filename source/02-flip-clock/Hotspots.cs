using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;

namespace DesktopFlipClock
{
    [DataContract]
    public class HotspotTopic
    {
        [DataMember(Name = "id")] public string Id;
        [DataMember(Name = "label")] public string Label;
        [DataMember(Name = "group")] public string Group;
        [DataMember(Name = "query")] public string Query;
    }
    public static class HotspotTopics
    {
        public static readonly List<HotspotTopic> All = Load();
        public static readonly string[] Ids = All.Select(x => x.Id).ToArray();
        public static readonly string[] Labels = All.Select(x => x.Label).ToArray();
        static List<HotspotTopic> Load()
        {
            using (var file = typeof(HotspotTopics).Assembly.GetManifestResourceStream("DesktopFlipClock.hotspot_topics.json"))
                return (List<HotspotTopic>)new DataContractJsonSerializer(typeof(List<HotspotTopic>)).ReadObject(file);
        }
        public static string Label(string id) { int index = Array.IndexOf(Ids, id); return index >= 0 ? Labels[index] : id; }
        public static bool Valid(IEnumerable<string> values)
        {
            if (values == null) return false;
            var items = values.ToList(); return items.Count >= 1 && items.Distinct().Count() == items.Count && items.All(x => Ids.Contains(x));
        }
        public static List<string> Defaults() { return new List<string> { "ai", "tech", "science" }; }
    }
    [DataContract]
    public class HotspotItem
    {
        [DataMember(Name = "id")] public string Id;
        [DataMember(Name = "category")] public string Category;
        [DataMember(Name = "title")] public string Title;
        [DataMember(Name = "summary")] public string Summary;
        [DataMember(Name = "url")] public string Url;
        [DataMember(Name = "publishedAt")] public string PublishedAt;
        [DataMember(Name = "author")] public string Author;
        [DataMember(Name = "signal")] public string Signal;
    }
    [DataContract]
    public class HotspotBatch
    {
        [DataMember(Name = "version")] public int Version;
        [DataMember(Name = "generatedAt")] public string GeneratedAt;
        [DataMember(Name = "directions")] public List<string> Directions;
        [DataMember(Name = "items")] public List<HotspotItem> Items;
    }
    [DataContract]
    public class HotspotStatus
    {
        [DataMember(Name = "checkedAt")] public string CheckedAt;
        [DataMember(Name = "state")] public string State;
        [DataMember(Name = "note")] public string Note;
    }
    public static class HotspotStore
    {
        // Publisher and reader share an install-relative path, independent of
        // launcher's profile/environment and current working directory.
        public static string DirectoryPath { get { return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "data", "hotspots"); } }
        public static string FeedPath { get { return Path.Combine(DirectoryPath, "latest.json"); } }
        public static T Read<T>(string path) where T : class
        {
            try
            {
                // Open the published handle directly: Exists hides access failures and
                // checking FileInfo before opening also races atomic file replacement.
                using (var file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    if (file.Length > 1024 * 1024) throw new InvalidDataException("热点文件过大。");
                    return new DataContractJsonSerializer(typeof(T)).ReadObject(file) as T;
                }
            }
            catch (FileNotFoundException) { return null; }
            catch (DirectoryNotFoundException) { return null; }
        }
        public static bool SafeUrl(string url)
        {
            Uri uri;
            return Uri.TryCreate(url, UriKind.Absolute, out uri) && uri.Scheme == "https" && string.IsNullOrEmpty(uri.UserInfo) && uri.IsDefaultPort &&
                (uri.Host == "x.com" || uri.Host == "www.x.com" || uri.Host == "twitter.com" || uri.Host == "www.twitter.com") &&
                Regex.IsMatch(uri.AbsolutePath, @"^/(?:[A-Za-z0-9_]+/status/\d+|i/trending/\d+)/?$");
        }
        public static List<HotspotItem> Select(HotspotBatch batch, IEnumerable<string> topics, DateTimeOffset now)
        {
            var result = new List<HotspotItem>(); var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            DateTimeOffset generated;
            if (batch == null || batch.Version != 1 || batch.Items == null || !DateTimeOffset.TryParse(batch.GeneratedAt, out generated) || generated > now.AddMinutes(10)) return result;
            foreach (var item in batch.Items)
            {
                DateTimeOffset published;
                if (item == null || !topics.Contains(item.Category) || !SafeUrl(item.Url) || string.IsNullOrWhiteSpace(item.Title) || string.IsNullOrWhiteSpace(item.Summary) ||
                    !DateTimeOffset.TryParse(item.PublishedAt, out published) || published > now.AddMinutes(10) || published < now.AddHours(-48)) continue;
                string canonical = new Uri(item.Url).GetLeftPart(UriPartial.Path).TrimEnd('/');
                if (!seen.Add(canonical)) continue;
                result.Add(item); if (result.Count == 10) break;
            }
            return result;
        }
    }
    public class HotspotPanel : Border
    {
        readonly Preferences settings;
        readonly StackPanel list = new StackPanel();
        readonly TextBlock count = new TextBlock(), status = new TextBlock(), directions = new TextBlock();
        readonly DispatcherTimer timer = new DispatcherTimer();
        HotspotBatch batch;
        HotspotStatus sourceStatus;
        string lastSignature;
        bool preview;
        readonly string feedDirectory;
        readonly bool diagnostics;
        internal string LastReadError { get; private set; }
        public int VisibleCount { get; private set; }
        static Brush Color(string value) { return (Brush)new BrushConverter().ConvertFromString(value); }
        public HotspotPanel(Preferences preferences, Action configure)
            : this(preferences, configure, null) { }
        internal HotspotPanel(Preferences preferences, Action configure, string directory)
        {
            settings = preferences;
            diagnostics = directory == null;
            feedDirectory = directory ?? HotspotStore.DirectoryPath;
            Background = Color("#131316"); BorderBrush = Color("#242429"); BorderThickness = new Thickness(1); CornerRadius = new CornerRadius(16); Padding = new Thickness(20, 17, 20, 14);
            System.Windows.Documents.TextElement.SetFontFamily(this, new FontFamily("Microsoft YaHei UI"));
            var content = new Grid(); content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); content.RowDefinitions.Add(new RowDefinition()); content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var header = new Grid(); header.ColumnDefinitions.Add(new ColumnDefinition()); header.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var heading = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            heading.Children.Add(new TextBlock { Text = "X 热点精选", Foreground = Color("#EBEBEF"), FontSize = 17 });
            count.FontSize = 11; count.Foreground = Color("#92929D"); count.Margin = new Thickness(9, 5, 0, 0); heading.Children.Add(count); header.Children.Add(heading);
            var choose = new Button { Content = "关注方向", FontSize = 12, Foreground = Color("#D5BC8F"), Background = Color("#242329"), BorderThickness = new Thickness(0), Padding = new Thickness(9, 5, 9, 5), Cursor = System.Windows.Input.Cursors.Hand };
            choose.Click += delegate { configure(); };
            var actions = new StackPanel { Orientation = Orientation.Horizontal };
            var refresh = new Button { Content = "立即刷新", ToolTip = "重新读取已采集的本地热点；联网采集仍按半小时运行。", FontSize = 12, Foreground = Color("#C4C4CE"), Background = Color("#242329"), BorderThickness = new Thickness(0), Padding = new Thickness(9, 5, 9, 5), Margin = new Thickness(0, 0, 8, 0), Cursor = System.Windows.Input.Cursors.Hand };
            refresh.Click += delegate { Apply(); }; actions.Children.Add(refresh); actions.Children.Add(choose);
            Grid.SetColumn(actions, 1); header.Children.Add(actions); content.Children.Add(header);
            directions.FontSize = 11; directions.Foreground = Color("#91919C"); directions.TextWrapping = TextWrapping.Wrap; directions.Margin = new Thickness(0, 9, 0, 13); Grid.SetRow(directions, 1); content.Children.Add(directions);
            var scroll = new ScrollViewer { Content = list, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Padding = new Thickness(0, 0, 5, 0) };
            Grid.SetRow(scroll, 2); content.Children.Add(scroll);
            var footer = new Grid { Margin = new Thickness(0, 13, 0, 0) };
            footer.ColumnDefinitions.Add(new ColumnDefinition()); footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            status.FontSize = 11; status.Foreground = Color("#92929D"); status.TextWrapping = TextWrapping.Wrap; status.VerticalAlignment = VerticalAlignment.Center; footer.Children.Add(status);
            var archive = new Button { Content = "采集记录", ToolTip = "按日期查看已保存在本机的热点摘要、原帖链接和核验说明。", FontSize = 12, Foreground = Color("#C4C4CE"), Background = Color("#242329"), BorderThickness = new Thickness(0), Padding = new Thickness(9, 5, 9, 5), Margin = new Thickness(10, 0, 0, 0), VerticalAlignment = VerticalAlignment.Bottom, Cursor = System.Windows.Input.Cursors.Hand };
            archive.Click += delegate
            {
                if (preview) return;
                string index = Path.Combine(feedDirectory, "archive", "index.html");
                try
                {
                    if (!File.Exists(index)) { MessageBox.Show("采集记录尚未生成；下一轮采集完成后即可查看。", "采集记录"); return; }
                    System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(index) { UseShellExecute = true });
                }
                catch (Exception ex) { MessageBox.Show("无法打开采集记录：" + ex.Message, "采集记录"); }
            };
            Grid.SetColumn(archive, 1); footer.Children.Add(archive); Grid.SetRow(footer, 3); content.Children.Add(footer);
            Child = content; MouseLeftButtonDown += delegate(object sender, System.Windows.Input.MouseButtonEventArgs e) { e.Handled = true; };
            timer.Interval = TimeSpan.FromSeconds(10); timer.Tick += delegate { Refresh(); };
            Loaded += delegate { Apply(); };
            IsVisibleChanged += delegate { if (IsVisible) Apply(); };
        }
        public void Start() { timer.Start(); Refresh(); }
        public void Stop() { timer.Stop(); }
        public void Apply() { lastSignature = null; Refresh(); }
        public void Refresh()
        {
            if (preview) { Render(); return; }
            try
            {
                var nextBatch = HotspotStore.Read<HotspotBatch>(Path.Combine(feedDirectory, "latest.json"));
                var nextStatus = HotspotStore.Read<HotspotStatus>(Path.Combine(feedDirectory, "status.json"));
                // A failed or temporarily absent update must not erase displayed data.
                if (nextBatch == null && batch != null) throw new IOException("热点文件暂不可用，保留上次内容并自动重试。");
                batch = nextBatch; sourceStatus = nextStatus;
                string content = batch == null || batch.Items == null ? "" : string.Join("\n", batch.Items.Where(x => x != null).Select(x => x.Category + "|" + x.Title + "|" + x.Summary + "|" + x.Url + "|" + x.PublishedAt + "|" + x.Author + "|" + x.Signal));
                string fingerprint = string.Join(",", settings.HotspotDirections) + "|" + (batch == null ? "" : batch.GeneratedAt) + "|" + content + "|" + (sourceStatus == null ? "" : sourceStatus.CheckedAt + sourceStatus.State + sourceStatus.Note) + "|" + DateTime.Now.ToString("yyyyMMddHHmm");
                if (fingerprint != lastSignature || LastReadError != null) { Render(); lastSignature = fingerprint; }
                LastReadError = null;
            }
            catch (Exception ex) { LastReadError = ex.Message; status.Text = "热点读取失败，将自动重试；也可点击立即刷新。\n" + ex.Message; WriteDiagnostics(ex); return; }
            WriteDiagnostics(null);
        }
        void WriteDiagnostics(Exception error)
        {
            if (!diagnostics) return;
            try
            {
                File.WriteAllLines(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "hotspots-runtime.txt"), new[] {
                    "checkedAt=" + DateTimeOffset.Now.ToString("o"),
                    "processId=" + System.Diagnostics.Process.GetCurrentProcess().Id,
                    "identity=" + System.Security.Principal.WindowsIdentity.GetCurrent().Name,
                    "feedPath=" + Path.Combine(feedDirectory, "latest.json"),
                    "exists=" + File.Exists(Path.Combine(feedDirectory, "latest.json")),
                    "directoryExists=" + Directory.Exists(feedDirectory),
                    "generatedAt=" + (batch == null ? "" : batch.GeneratedAt),
                    "visibleCount=" + VisibleCount,
                    "firstTitle=" + (VisibleCount == 0 || batch == null ? "" : HotspotStore.Select(batch, settings.HotspotDirections, DateTimeOffset.Now).First().Title),
                    "timerEnabled=" + timer.IsEnabled,
                    "status=" + status.Text,
                    "error=" + (error == null ? "" : error.ToString()) });
            }
            catch { }
        }
        public void Preview(HotspotBatch example) { preview = true; timer.Stop(); batch = example; Render(); }
        void Render()
        {
            directions.ToolTip = string.Join(" · ", settings.HotspotDirections.Select(HotspotTopics.Label));
            directions.Text = string.Join(" · ", settings.HotspotDirections.Take(3).Select(HotspotTopics.Label)) + (settings.HotspotDirections.Count > 3 ? " 等" + settings.HotspotDirections.Count + "个方向" : "");
            DateTimeOffset now = preview ? DateTimeOffset.Parse(batch.GeneratedAt, CultureInfo.InvariantCulture) : DateTimeOffset.Now;
            var items = HotspotStore.Select(batch, settings.HotspotDirections, now); VisibleCount = items.Count;
            count.Text = items.Count == 0 ? "" : items.Count + " / 10"; list.Children.Clear();
            int index = 0;
            foreach (var item in items)
            {
                var row = new Grid { Margin = new Thickness(0, 0, 0, 16) };
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(28) }); row.ColumnDefinitions.Add(new ColumnDefinition());
                row.Children.Add(new TextBlock { Text = (++index).ToString("00"), FontSize = 12, Foreground = Color("#B6A17F"), Margin = new Thickness(0, 2, 5, 0) });
                var body = new StackPanel();
                body.Children.Add(new TextBlock { Text = item.Title, FontSize = 14, Foreground = Color("#E8E8ED"), TextWrapping = TextWrapping.Wrap });
                body.Children.Add(new TextBlock { Text = item.Summary, FontSize = 12, Foreground = Color("#A2A2AE"), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 4, 0, 0) });
                DateTimeOffset published; DateTimeOffset.TryParse(item.PublishedAt, out published);
                body.Children.Add(new TextBlock { Text = HotspotTopics.Label(item.Category) + " · " + published.ToLocalTime().ToString("M/d HH:mm") + " · " + (item.Author ?? "X"), FontSize = 10.5, Foreground = Color("#868692"), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 5, 0, 0) });
                Grid.SetColumn(body, 1); row.Children.Add(body);
                var button = new Button { Content = row, Background = Brushes.Transparent, BorderThickness = new Thickness(0), Padding = new Thickness(0), HorizontalContentAlignment = HorizontalAlignment.Stretch, ToolTip = item.Signal ?? "打开 X 原帖", Cursor = System.Windows.Input.Cursors.Hand };
                string url = item.Url; button.Click += delegate
                {
                    if (preview || !HotspotStore.SafeUrl(url)) return;
                    try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(url) { UseShellExecute = true }); }
                    catch { MessageBox.Show("无法打开浏览器，请检查默认浏览器设置。", "X 热点"); }
                };
                list.Children.Add(button);
            }
            if (items.Count == 0)
                list.Children.Add(new TextBlock { Text = batch == null ? "正在等待首批热点\n后台每半小时整理一次，完成后会自动显示。" : "当前方向暂无可显示的新热点\n已保存的关注方向将在下一轮采集中使用。", FontSize = 14, Foreground = Color("#A2A2AE"), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 15, 0, 0) });
            if (preview) status.Text = "布局示例 · 每30分钟整理";
            else
            {
                DateTimeOffset generated;
                string stamp = batch != null && DateTimeOffset.TryParse(batch.GeneratedAt, out generated) ? "更新于 " + generated.ToLocalTime().ToString("M/d HH:mm") : "尚未完成首轮更新";
                bool failed = sourceStatus != null && sourceStatus.State == "error";
                bool changedDirections = batch != null && batch.Directions != null && !new HashSet<string>(batch.Directions).SetEquals(settings.HotspotDirections);
                if (failed) status.Text = "更新失败 · " + stamp + "\n" + sourceStatus.Note;
                else if (changedDirections) status.Text = stamp + " · 已按当前方向筛选 " + items.Count + " 条\n方向已更改，下一轮将按新选择整理。";
                else if (batch != null && DateTimeOffset.TryParse(batch.GeneratedAt, out generated) && DateTimeOffset.Now - generated > TimeSpan.FromMinutes(45)) status.Text = "更新延迟 · " + stamp;
                else status.Text = stamp + " · 每30分钟整理" + (items.Count < 10 && batch != null ? "\n本轮可核实内容不足10条" : "");
            }
        }
        public static HotspotBatch Example()
        {
            DateTimeOffset now = new DateTimeOffset(2026, 11, 3, 9, 24, 0, TimeSpan.FromHours(8));
            string[] titles = { "模型后训练工具发布新版本", "科研团队开放实验代码与数据", "新款移动设备公布关键规格", "开发者分享多智能体协作实践", "论文讨论长上下文模型的可靠性", "本地AI工具改善离线推理体验", "开源模型新增多模态能力", "研究提出新的评测方法", "硬件团队展示低功耗计算方案", "社区讨论AI辅助科研的验证边界" };
            return new HotspotBatch { Version = 1, GeneratedAt = now.ToString("o"), Directions = HotspotTopics.Defaults(), Items = titles.Select((title, i) => new HotspotItem { Id = "example-" + i, Category = HotspotTopics.Ids[i % 3], Title = title, Summary = "这里展示一句中文摘要，点击条目可查看原帖与讨论。", Url = "https://x.com/example/status/" + (2000000000000000000L + i), PublishedAt = now.AddMinutes(-i * 12).ToString("o"), Author = "示例来源" }).ToList() };
        }
    }
}
