using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;

namespace DesktopFlipClock
{
    public class AgendaTask
    {
        public DateTime Date;
        public string Text, Time, FilePath;
        public int Line, SortMinute = 1440;
        public bool Completed;
    }
    public class AgendaDay
    {
        public DateTime Date;
        public string FilePath;
        public bool HasEntry;
        public List<AgendaTask> Tasks = new List<AgendaTask>();
    }
    public class AgendaResult
    {
        public List<AgendaDay> Days = new List<AgendaDay>();
        public string Error;
    }

    public static class AgendaReader
    {
        public static int NormalizeDays(int count) { return count >= 4 ? 5 : count >= 2 ? 3 : 1; }
        public static IEnumerable<DateTime> Dates(DateTime today, int count)
        {
            int days = NormalizeDays(count);
            for (int i = -days / 2; i <= days / 2; i++) yield return today.Date.AddDays(i);
        }
        public static string DayName(DateTime date, DateTime today)
        {
            int offset = (date.Date - today.Date).Days;
            switch (offset) { case -2: return "前天"; case -1: return "昨天"; case 0: return "今天"; case 1: return "明天"; case 2: return "后天"; default: return date.ToString("M月d日"); }
        }
        static readonly Regex DayPattern = new Regex(@"^\s*(?:#{1,6}\s*)?(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s+.*)?\s*$");
        static readonly Regex TaskPattern = new Regex(@"^\s*[-*+]\s+\[([ xX])\]\s*(.*?)\s*$");
        static readonly Regex TimePattern = new Regex(@"^\s*(?:⏰\s*)?(?<hour>[01]?\d|2[0-3])[:：](?<minute>[0-5]\d)(?:\s*[-–—~～]\s*(?:[01]?\d|2[0-3])[:：][0-5]\d)?(?:\s+|$)");

        public static string ResolveFolder(string vault, string relativeFolder)
        {
            if (string.IsNullOrWhiteSpace(vault) || string.IsNullOrWhiteSpace(relativeFolder))
                throw new ArgumentException("请设置 Obsidian 库和日程目录。");
            string root = Path.GetFullPath(vault).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
            if (Path.IsPathRooted(relativeFolder)) throw new ArgumentException("日程目录应为库内相对路径。");
            string folder = Path.GetFullPath(Path.Combine(root, relativeFolder));
            if (!folder.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("日程目录必须位于 Obsidian 库内。");
            return folder;
        }
        public static string MonthPath(string folder, DateTime date)
        {
            return Path.Combine(folder, date.Year.ToString(CultureInfo.InvariantCulture), date.Year + "年" + date.Month + "月.md");
        }
        public static AgendaResult Read(string vault, string relativeFolder, DateTime today, int count)
        {
            var result = new AgendaResult();
            try
            {
                string folder = ResolveFolder(vault, relativeFolder);
                if (!Directory.Exists(folder)) throw new DirectoryNotFoundException();
                var cache = new Dictionary<string, Dictionary<DateTime, AgendaDay>>(StringComparer.OrdinalIgnoreCase);
                foreach (DateTime date in Dates(today, count))
                {
                    string path = MonthPath(folder, date);
                    if (!cache.ContainsKey(path))
                        cache[path] = File.Exists(path) ? Parse(File.ReadAllText(path), path) : new Dictionary<DateTime, AgendaDay>();
                    AgendaDay day;
                    if (!cache[path].TryGetValue(date, out day)) day = new AgendaDay { Date = date, FilePath = path };
                    result.Days.Add(day);
                }
            }
            catch (ArgumentException ex) { result.Error = ex.Message; }
            catch (DirectoryNotFoundException) { result.Error = "日程目录不存在，请在设置中检查来源。"; }
            catch (Exception ex)
            {
                result.Error = "暂时无法读取日程，请检查目录或文件权限。";
                App.Log("Agenda read: " + ex.GetType().Name);
            }
            return result;
        }
        public static Dictionary<DateTime, AgendaDay> Parse(string source, string path)
        {
            var result = new Dictionary<DateTime, AgendaDay>();
            AgendaDay current = null;
            char fence = '\0'; int fenceLength = 0;
            string[] lines = source.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n');
            for (int i = 0; i < lines.Length; i++)
            {
                string line = lines[i], trim = line.TrimStart();
                Match fenceMatch = Regex.Match(line, @"^ {0,3}(`{3,}|~{3,})(.*)$");
                if (fenceMatch.Success)
                {
                    string marker = fenceMatch.Groups[1].Value;
                    if (fence == '\0') { fence = marker[0]; fenceLength = marker.Length; }
                    else if (fence == marker[0] && marker.Length >= fenceLength && string.IsNullOrWhiteSpace(fenceMatch.Groups[2].Value)) fence = '\0';
                    continue;
                }
                if (fence != '\0') continue;
                Match dateMatch = DayPattern.Match(line);
                if (dateMatch.Success)
                {
                    DateTime date;
                    if (!DateTime.TryParseExact(dateMatch.Groups[1].Value + "-" + dateMatch.Groups[2].Value.PadLeft(2, '0') + "-" + dateMatch.Groups[3].Value.PadLeft(2, '0'), "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out date))
                    { current = null; continue; }
                    if (!result.TryGetValue(date, out current))
                    { current = new AgendaDay { Date = date, FilePath = path, HasEntry = true }; result[date] = current; }
                    continue;
                }
                if (Regex.IsMatch(trim, @"^#\s+")) { current = null; continue; }
                Match taskMatch = TaskPattern.Match(line);
                if (current == null || !taskMatch.Success || string.IsNullOrWhiteSpace(taskMatch.Groups[2].Value)) continue;
                string text = taskMatch.Groups[2].Value;
                text = Regex.Replace(text, @"\[\[([^\]|]+)\|([^\]]+)\]\]", "$2");
                text = Regex.Replace(text, @"\[\[([^\]]+)\]\]", "$1");
                text = Regex.Replace(text, @"\[([^\]]+)\]\([^)]*\)", "$1").Replace("**", "").Replace("`", "");
                var task = new AgendaTask { Date = current.Date, Text = text, FilePath = path, Line = i + 1, Completed = taskMatch.Groups[1].Value != " " };
                Match time = TimePattern.Match(text);
                if (time.Success)
                {
                    task.Time = time.Value.Trim().Replace('：', ':');
                    task.SortMinute = int.Parse(time.Groups["hour"].Value) * 60 + int.Parse(time.Groups["minute"].Value);
                    task.Text = text.Substring(time.Length).Trim();
                    if (task.Text.Length == 0) task.Text = "日程";
                }
                current.Tasks.Add(task);
            }
            return result;
        }
        public static string OpenUri(string path) { return "obsidian://open?path=" + Uri.EscapeDataString(Path.GetFullPath(path)); }
    }

    public class AgendaPanel : Border
    {
        readonly Preferences settings;
        readonly Action changed;
        readonly Action configure;
        readonly Grid dayGrid = new Grid();
        readonly TextBlock status = new TextBlock();
        readonly TextBlock countLabel = new TextBlock();
        readonly Button[] dayButtons = new Button[3];
        readonly DispatcherTimer timer = new DispatcherTimer();
        AgendaResult data;
        DateTime dataDate;
        string signature;
        int request;
        bool sideLayout, stopped;
        public bool PreviewMode;
        public string LastError { get { return data == null ? null : data.Error; } }
        public int VisibleDays { get { return dayGrid.Children.Count; } }
        internal Grid DayLayout { get { return dayGrid; } }
        internal bool AllDateHeadersInView
        {
            get
            {
                if (data == null || data.Error != null || dayGrid.ActualHeight <= 0 || dayGrid.Children.Count != data.Days.Count) return false;
                return dayGrid.Children.OfType<Grid>().All(g => {
                    var title = g.Children.OfType<TextBlock>().First();
                    Point p = title.TranslatePoint(new Point(), dayGrid);
                    return title.ActualHeight > 0 && p.Y >= -.5 && p.X >= -.5 && p.Y + title.ActualHeight <= dayGrid.ActualHeight + .5 && p.X + title.ActualWidth <= dayGrid.ActualWidth + .5;
                });
            }
        }
        static Brush Color(string value) { return (Brush)new BrushConverter().ConvertFromString(value); }

        public AgendaPanel(Preferences preferences, Action onChanged, Action onConfigure)
        {
            settings = preferences; changed = onChanged; configure = onConfigure;
            Background = Color("#131316"); BorderBrush = Color("#242429"); BorderThickness = new Thickness(1);
            CornerRadius = new CornerRadius(16); Padding = new Thickness(22, 18, 22, 13);
            System.Windows.Documents.TextElement.SetFontFamily(this, new FontFamily("Microsoft YaHei UI"));
            Resources.Add(typeof(System.Windows.Controls.Primitives.ScrollBar), System.Windows.Markup.XamlReader.Parse(@"
<Style xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation'
       xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml'
       xmlns:p='clr-namespace:System.Windows.Controls.Primitives;assembly=PresentationFramework'
       TargetType='{x:Type p:ScrollBar}'>
  <Setter Property='Width' Value='6'/>
  <Setter Property='Template'><Setter.Value>
    <ControlTemplate TargetType='{x:Type p:ScrollBar}'>
      <Grid Background='Transparent'>
        <Track x:Name='PART_Track' IsDirectionReversed='True' Orientation='Vertical'>
          <Track.DecreaseRepeatButton><RepeatButton Command='{x:Static p:ScrollBar.PageUpCommand}'><RepeatButton.Template><ControlTemplate><Border Background='Transparent'/></ControlTemplate></RepeatButton.Template></RepeatButton></Track.DecreaseRepeatButton>
          <Track.Thumb><Thumb><Thumb.Template><ControlTemplate><Border Background='#454550' CornerRadius='3' Margin='0,2'/></ControlTemplate></Thumb.Template></Thumb></Track.Thumb>
          <Track.IncreaseRepeatButton><RepeatButton Command='{x:Static p:ScrollBar.PageDownCommand}'><RepeatButton.Template><ControlTemplate><Border Background='Transparent'/></ControlTemplate></RepeatButton.Template></RepeatButton></Track.IncreaseRepeatButton>
        </Track>
      </Grid>
    </ControlTemplate>
  </Setter.Value></Setter>
</Style>"));
            var content = new Grid();
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            content.RowDefinitions.Add(new RowDefinition());
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var header = new Grid { Margin = new Thickness(0, 0, 0, 14) };
            header.ColumnDefinitions.Add(new ColumnDefinition()); header.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var heading = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            heading.Children.Add(new TextBlock { Text = "日程", Foreground = Color("#EBEBEF"), FontSize = 18 });
            countLabel.Foreground = Color("#8C8C97"); countLabel.FontSize = 12; countLabel.Margin = new Thickness(12, 5, 0, 0);
            heading.Children.Add(countLabel); header.Children.Add(heading);
            var days = new StackPanel { Orientation = Orientation.Horizontal }; Grid.SetColumn(days, 1); header.Children.Add(days);
            for (int i = 0; i < 3; i++)
            {
                int range = i * 2 + 1;
                var button = SmallButton(range + "天");
                button.ToolTip = range == 1 ? "只显示今天" : range == 3 ? "昨天、今天、明天" : "前天、昨天、今天、明天、后天";
                button.Margin = new Thickness(3, 0, 0, 0);
                button.Click += delegate { settings.AgendaDays = range; signature = null; changed(); Refresh(); };
                dayButtons[i] = button; days.Children.Add(button);
            }
            content.Children.Add(header);
            // Date headers must stay in view: scroll each day's tasks, never the
            // entire date range (which previously pushed today below the fold).
            Grid.SetRow(dayGrid, 1); content.Children.Add(dayGrid);
            var footer = new Grid { Margin = new Thickness(0, 13, 0, 0) };
            footer.ColumnDefinitions.Add(new ColumnDefinition()); footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            status.FontSize = 11; status.Foreground = Color("#84848E"); status.VerticalAlignment = VerticalAlignment.Center;
            footer.Children.Add(status);
            var source = SmallButton("日程来源"); source.Click += delegate { configure(); };
            Grid.SetColumn(source, 1); footer.Children.Add(source);
            Grid.SetRow(footer, 2); content.Children.Add(footer); Child = content;
            PreviewMouseLeftButtonDown += delegate(object sender, System.Windows.Input.MouseButtonEventArgs e)
            { /* Buttons and text selection inside this panel must never drag the clock window. */ };
            MouseLeftButtonDown += delegate(object sender, System.Windows.Input.MouseButtonEventArgs e) { e.Handled = true; };
            timer.Interval = TimeSpan.FromSeconds(15); timer.Tick += delegate { Refresh(); };
            SizeChanged += delegate(object sender, SizeChangedEventArgs e)
            { if ((e.PreviousSize.Width < 680) != (e.NewSize.Width < 680)) Render(); };
        }

        static Button SmallButton(string label)
        {
            return new Button
            {
                Content = label, Foreground = Color("#B8B8C2"), Background = Color("#202025"), BorderThickness = new Thickness(0),
                Padding = new Thickness(10, 5, 10, 5), FontSize = 12, Cursor = System.Windows.Input.Cursors.Hand,
                Focusable = true
            };
        }
        public void Start() { stopped = false; timer.Start(); Refresh(); }
        public void Stop() { stopped = true; ++request; timer.Stop(); }
        public void SetSideLayout(bool side)
        {
            if (sideLayout == side && dayGrid.Children.Count > 0) return;
            sideLayout = side; Render();
        }
        public void Apply()
        {
            for (int i = 0; i < dayButtons.Length; i++)
            {
                dayButtons[i].Background = Color(settings.AgendaDays == i * 2 + 1 ? "#DDDDE3" : "#202025");
                dayButtons[i].Foreground = Color(settings.AgendaDays == i * 2 + 1 ? "#161619" : "#B8B8C2");
            }
            Render();
        }
        public async void Refresh()
        {
            if (PreviewMode || stopped) return;
            int current = ++request;
            string vault = settings.ObsidianVault, folder = settings.ScheduleFolder;
            DateTime today = DateTime.Today; int days = settings.AgendaDays;
            try
            {
                AgendaResult result = await Task.Run(delegate { return AgendaReader.Read(vault, folder, today, days); });
                if (stopped || current != request) return;
                string nextSignature = days + "|" + today.ToString("yyyy-MM-dd") + "|" + settings.AgendaCompleted + "|" + result.Error + "|" +
                    string.Join("\n", result.Days.SelectMany(d => new[] { d.Date.ToString("s"), d.HasEntry.ToString() }.Concat(d.Tasks.Select(t => t.Line + ":" + t.Completed + ":" + t.Text + ":" + t.Time))));
                data = result; dataDate = today;
                status.Text = result.Error == null ? "Obsidian · 已同步 " + DateTime.Now.ToString("HH:mm") : "日程读取失败";
                if (nextSignature != signature) { signature = nextSignature; Render(); }
                UpdateLayout();
                try
                {
                    File.WriteAllLines(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "agenda-runtime.txt"), new[] {
                        "checkedAt=" + DateTimeOffset.Now.ToString("o"),
                        "processId=" + System.Diagnostics.Process.GetCurrentProcess().Id,
                        "today=" + today.ToString("yyyy-MM-dd"),
                        "range=" + days,
                        "dates=" + string.Join(",", result.Days.Select(d => d.Date.ToString("yyyy-MM-dd"))),
                        "taskCounts=" + string.Join(",", result.Days.Select(d => d.Tasks.Count.ToString())),
                        "panelSize=" + ActualWidth + "x" + ActualHeight,
                        "layoutColumns=" + dayGrid.ColumnDefinitions.Count,
                        "layoutRows=" + dayGrid.RowDefinitions.Count,
                        "allDateHeadersInView=" + AllDateHeadersInView,
                        "error=" + result.Error });
                }
                catch { /* Diagnostics must not interrupt the read-only agenda. */ }
            }
            catch (Exception ex) { App.Log("Agenda refresh: " + ex.GetType().Name); status.Text = "日程读取失败，请检查来源"; }
        }
        public void Preview(AgendaResult result, DateTime today, bool example)
        {
            PreviewMode = true; timer.Stop(); ++request; data = result; dataDate = today;
            status.Text = example ? "Obsidian · 布局示例" : "Obsidian · 实际记录"; Apply();
        }
        public void Render()
        {
            dayGrid.Children.Clear(); dayGrid.ColumnDefinitions.Clear(); dayGrid.RowDefinitions.Clear();
            if (data == null) { countLabel.Text = ""; dayGrid.Children.Add(Empty("正在读取日程…")); return; }
            if (data.Error != null)
            {
                countLabel.Text = "";
                var error = new TextBlock { Text = data.Error, TextWrapping = TextWrapping.Wrap, Foreground = Color("#D5BC8F"), FontSize = 14, VerticalAlignment = VerticalAlignment.Center };
                dayGrid.Children.Add(error); return;
            }
            int pending = data.Days.Sum(d => d.Tasks.Count(t => !t.Completed));
            countLabel.Text = pending == 0 ? "" : pending + " 项待办";
            int columns = !sideLayout && ActualWidth >= 680 ? data.Days.Count : data.Days.Count == 5 ? 2 : 1;
            int rows = (data.Days.Count + columns - 1) / columns;
            for (int c = 0; c < columns; c++) dayGrid.ColumnDefinitions.Add(new ColumnDefinition());
            for (int r = 0; r < rows; r++) dayGrid.RowDefinitions.Add(new RowDefinition());
            for (int i = 0; i < data.Days.Count; i++)
            {
                AgendaDay day = data.Days[i];
                bool compact = columns > 1;
                var group = new Grid { Tag = day.Date, Margin = new Thickness(i % columns == 0 ? 0 : 9, i < columns ? 0 : 8, i % columns == columns - 1 ? 0 : 9, 0), ClipToBounds = true };
                group.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); group.RowDefinitions.Add(new RowDefinition());
                string name = AgendaReader.DayName(day.Date, dataDate);
                string label = name + "  " + day.Date.ToString("M月d日");
                var dayTitle = new TextBlock { Tag = "agenda-day-header", Text = label, Foreground = Color(day.Date == dataDate ? "#E5C38E" : "#A2A2AD"), FontWeight = day.Date == dataDate ? FontWeights.SemiBold : FontWeights.Normal, FontSize = 13, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 10) };
                group.Children.Add(dayTitle);
                var items = new StackPanel();
                var tasks = day.Tasks.Where(t => settings.AgendaCompleted || !t.Completed).OrderBy(t => t.Completed).ThenBy(t => t.SortMinute).ThenBy(t => t.Line).ToList();
                if (tasks.Count == 0)
                {
                    int done = day.Tasks.Count(t => t.Completed);
                    items.Children.Add(Empty(done > 0 ? "已完成全部 " + done + " 项" : day.HasEntry ? "暂无待办" : "尚无日程记录"));
                }
                bool pendingHeadingShown = false;
                foreach (AgendaTask task in tasks)
                {
                    string metadata = task.Completed ? "已完成" : task.Time;
                    if (!task.Completed && string.IsNullOrEmpty(task.Time) && !pendingHeadingShown)
                    {
                        items.Children.Add(new TextBlock { Text = "待办", FontSize = 11, Foreground = Color("#B3A083"), Margin = new Thickness(0, 0, 0, 5) });
                        pendingHeadingShown = true;
                    }
                    bool hasMetadata = !string.IsNullOrEmpty(metadata);
                    var row = new Grid { Margin = new Thickness(0, 0, 0, 12) };
                    if (hasMetadata)
                    {
                        if (compact) { row.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); row.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); }
                        else { row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(task.Time == null || task.Time.Length <= 5 ? 55 : 99) }); row.ColumnDefinitions.Add(new ColumnDefinition()); }
                        row.Children.Add(new TextBlock { Text = metadata, FontSize = 11, Foreground = Color(task.Completed ? "#74747F" : "#B3A083"), Margin = compact ? new Thickness(0, 0, 0, 3) : new Thickness(0, 3, 8, 0), TextWrapping = TextWrapping.Wrap });
                    }
                    var text = new TextBlock { Text = task.Text, TextWrapping = TextWrapping.Wrap, FontSize = 14, Foreground = Color(task.Completed ? "#777782" : "#E0E0E6") };
                    if (task.Completed) text.TextDecorations = TextDecorations.Strikethrough;
                    if (hasMetadata) { if (compact) Grid.SetRow(text, 1); else Grid.SetColumn(text, 1); } row.Children.Add(text);
                    var open = new Button { Content = row, Background = Brushes.Transparent, BorderThickness = new Thickness(0), Padding = new Thickness(0), HorizontalContentAlignment = HorizontalAlignment.Stretch, Cursor = System.Windows.Input.Cursors.Hand, ToolTip = "在 Obsidian 中打开原记录" };
                    string file = task.FilePath;
                    open.Click += delegate { OpenNote(file); };
                    items.Children.Add(open);
                }
                var taskScroll = new ScrollViewer { Content = items, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Padding = new Thickness(0, 0, 4, 0) };
                Grid.SetRow(taskScroll, 1); group.Children.Add(taskScroll);
                Grid.SetRow(group, i / columns); Grid.SetColumn(group, i % columns);
                dayGrid.Children.Add(group);
            }
        }
        static TextBlock Empty(string text)
        {
            return new TextBlock { Text = text, Foreground = Color("#8E8E99"), FontSize = 13, Margin = new Thickness(0, 5, 0, 0), TextWrapping = TextWrapping.Wrap };
        }
        public static void OpenNote(string file)
        {
            if (!File.Exists(file)) return;
            try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(AgendaReader.OpenUri(file)) { UseShellExecute = true }); }
            catch { MessageBox.Show("无法打开 Obsidian，请确认已安装并关联 Obsidian 链接。", "翻页时钟"); }
        }
    }
}
