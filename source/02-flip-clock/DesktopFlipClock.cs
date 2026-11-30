using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using System.Windows.Shell;
using System.Windows.Threading;

namespace DesktopFlipClock
{
    [DataContract]
    public class Preferences
    {
        [DataMember] public double Width = 1000;
        [DataMember] public double Height = 640;
        [DataMember] public double Left = -1;
        [DataMember] public double Top = -1;
        [DataMember] public bool Pinned = false;
        [DataMember] public bool Seconds = true;
        [DataMember] public bool Date = true;
        [DataMember] public bool Hour12 = false;
        [DataMember] public bool Animation = true;
        [DataMember] public string Quote = "把时间，留给重要的事。";
        [DataMember] public bool AgendaEnabled = false;
        [DataMember] public int AgendaDays = 1;
        [DataMember] public string AgendaLayout = "auto";
        [DataMember] public bool AgendaCompleted = false;
        [DataMember] public string ObsidianVault = "";
        [DataMember] public string ScheduleFolder = "";
        [DataMember] public bool HotspotsEnabled = false;
        [DataMember] public List<string> HotspotDirections = HotspotTopics.Defaults();
        [DataMember] public string InfoTab = "hotspots";

        [OnDeserializing]
        void SetNewDefaults(StreamingContext context)
        {
            AgendaEnabled = false; AgendaDays = 1; AgendaLayout = "auto";
            ObsidianVault = ""; ScheduleFolder = "";
            HotspotsEnabled = false; HotspotDirections = HotspotTopics.Defaults(); InfoTab = "hotspots";
        }

        public static Preferences Load(string path)
        {
            try
            {
                using (var stream = File.OpenRead(path))
                {
                    var value = (Preferences)new DataContractJsonSerializer(typeof(Preferences)).ReadObject(stream);
                    value.AgendaDays = AgendaReader.NormalizeDays(value.AgendaDays);
                    return value;
                }
            }
            catch { return new Preferences(); }
        }

        public void Save(string path)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string temporary = path + ".tmp";
            using (var stream = File.Create(temporary))
                new DataContractJsonSerializer(typeof(Preferences)).WriteObject(stream, this);
            if (File.Exists(path)) File.Replace(temporary, path, null);
            else File.Move(temporary, path);
        }
    }

    public class FlipCard : Grid
    {
        const double CardWidth = 280, CardHeight = 250;
        readonly Grid face;
        string current;
        int generation;
        public string Value { get { return current; } }
        public bool IsAnimating { get { return Children.Count > 4; } }

        static Grid MakeFace(string text)
        {
            var panel = new Grid { Width = CardWidth, Height = CardHeight, IsHitTestVisible = false };
            var fill = new LinearGradientBrush(Color.FromRgb(43, 43, 46), Color.FromRgb(33, 33, 36), 90);
            panel.Children.Add(new Border { Background = fill, CornerRadius = new CornerRadius(22) });
            panel.Children.Add(new TextBlock
            {
                Text = text, Foreground = Brushes.White, FontFamily = new FontFamily("Arial"),
                FontWeight = FontWeights.Bold, FontSize = 201, LineHeight = 220,
                LineStackingStrategy = LineStackingStrategy.BlockLineHeight,
                TextAlignment = TextAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(-6, -7, -6, 0)
            });
            return panel;
        }

        public FlipCard()
        {
            Width = CardWidth; Height = CardHeight;
            face = MakeFace("00");
            Children.Add(face);
            AddSeam();
        }

        void AddSeam()
        {
            var seam = new Border
            {
                Height = 5, Background = new SolidColorBrush(Color.FromRgb(7, 7, 8)),
                VerticalAlignment = VerticalAlignment.Center, IsHitTestVisible = false
            };
            Panel.SetZIndex(seam, 100); Children.Add(seam);
            foreach (var alignment in new[] { HorizontalAlignment.Left, HorizontalAlignment.Right })
            {
                var hinge = new Border
                {
                    Width = 6, Height = 18, CornerRadius = new CornerRadius(2),
                    Background = new SolidColorBrush(Color.FromRgb(16, 16, 18)),
                    VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = alignment,
                    IsHitTestVisible = false
                };
                Panel.SetZIndex(hinge, 101); Children.Add(hinge);
            }
        }

        public void SetValue(string next, bool animate)
        {
            if (current == next) return;
            int thisGeneration = ++generation;
            string old = current;
            current = next;
            for (int i = Children.Count - 1; i >= 0; i--)
                if (Children[i] is Grid && Children[i] != face) Children.RemoveAt(i);
            ((TextBlock)face.Children[1]).Text = next;
            if (!animate || old == null) return;

            Grid top = MakeFace(old), bottomOld = MakeFace(old), bottomNew = MakeFace(next);
            top.Clip = new RectangleGeometry(new Rect(0, 0, CardWidth, CardHeight / 2));
            bottomOld.Clip = bottomNew.Clip = new RectangleGeometry(new Rect(0, CardHeight / 2, CardWidth, CardHeight / 2));
            top.RenderTransformOrigin = bottomNew.RenderTransformOrigin = new Point(.5, .5);
            var topScale = new ScaleTransform(1, 1);
            var bottomScale = new ScaleTransform(1, 0);
            top.RenderTransform = topScale;
            bottomNew.RenderTransform = bottomScale;
            Panel.SetZIndex(bottomOld, 1); Panel.SetZIndex(top, 2); Panel.SetZIndex(bottomNew, 3);
            Children.Add(bottomOld); Children.Add(top); Children.Add(bottomNew);
            var fold = new DoubleAnimation(1, 0, TimeSpan.FromMilliseconds(145));
            fold.EasingFunction = new QuadraticEase { EasingMode = EasingMode.EaseIn };
            fold.Completed += delegate
            {
                if (generation != thisGeneration) return;
                Children.Remove(top); Children.Remove(bottomOld);
                var unfold = new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(180));
                unfold.EasingFunction = new QuadraticEase { EasingMode = EasingMode.EaseOut };
                unfold.Completed += delegate { Children.Remove(bottomNew); };
                bottomScale.BeginAnimation(ScaleTransform.ScaleYProperty, unfold);
            };
            topScale.BeginAnimation(ScaleTransform.ScaleYProperty, fold);
        }
    }

    public class ClockWindow : Window
    {
        readonly Preferences settings;
        readonly string settingsPath;
        readonly bool testMode;
        readonly Grid root = new Grid();
        readonly Grid toolbar = new Grid();
        readonly Grid workspace = new Grid();
        readonly Viewbox clockView;
        readonly AgendaPanel agenda;
        readonly HotspotPanel hotspots;
        readonly Grid infoHost = new Grid(), infoContent = new Grid();
        readonly StackPanel infoTabs = new StackPanel { Orientation = Orientation.Horizontal };
        readonly Button agendaTab, hotspotTab;
        string layoutFingerprint;
        readonly StackPanel cards = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Center };
        readonly FlipCard hours = new FlipCard(), minutes = new FlipCard(), seconds = new FlipCard();
        readonly TextBlock dateLabel = new TextBlock();
        readonly TextBlock quoteLabel = new TextBlock();
        readonly TextBlock periodLabel = new TextBlock();
        readonly Button pinButton;
        readonly DispatcherTimer ticker = new DispatcherTimer();
        readonly DispatcherTimer idle = new DispatcherTimer();
        readonly ContextMenu menu = new ContextMenu();
        readonly Dictionary<string, MenuItem> options = new Dictionary<string, MenuItem>();
        bool fullScreen;
        Rect beforeFullScreen;
        WindowState previousState;
        DateTime lastMouseMove;
        DateTime? fixedTime;
        int checkCount;

        static Brush Brush(string hex) { return (Brush)new BrushConverter().ConvertFromString(hex); }

        public ClockWindow(string configPath, bool testing)
        {
            settingsPath = configPath; testMode = testing;
            settings = Preferences.Load(configPath);
            settings.AgendaDays = AgendaReader.NormalizeDays(settings.AgendaDays);
            if (!HotspotTopics.Valid(settings.HotspotDirections)) settings.HotspotDirections = HotspotTopics.Defaults();
            if (settings.InfoTab != "agenda") settings.InfoTab = "hotspots";
            if (settings.AgendaLayout != "bottom" && settings.AgendaLayout != "side") settings.AgendaLayout = "auto";
            Title = "翻页时钟"; Background = Brush("#0B0B0D"); Foreground = Brushes.White;
            WindowStyle = WindowStyle.None; ResizeMode = ResizeMode.CanResize;
            MinWidth = 460; MinHeight = settings.AgendaEnabled || settings.HotspotsEnabled ? 520 : 245;
            Width = Clamp(settings.Width, MinWidth, SystemParameters.VirtualScreenWidth);
            Height = Clamp((settings.AgendaEnabled || settings.HotspotsEnabled) && settings.Height < 520 ? 640 : settings.Height, MinHeight, SystemParameters.VirtualScreenHeight);
            Topmost = settings.Pinned;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            if (settings.Left >= SystemParameters.VirtualScreenLeft && settings.Top >= SystemParameters.VirtualScreenTop &&
                settings.Left < SystemParameters.VirtualScreenLeft + SystemParameters.VirtualScreenWidth - 80 &&
                settings.Top < SystemParameters.VirtualScreenTop + SystemParameters.VirtualScreenHeight - 50 && settings.Left != -1)
            {
                WindowStartupLocation = WindowStartupLocation.Manual; Left = settings.Left; Top = settings.Top;
            }
            WindowChrome.SetWindowChrome(this, new WindowChrome
            {
                CaptionHeight = 0, ResizeBorderThickness = new Thickness(7),
                GlassFrameThickness = new Thickness(0), CornerRadius = new CornerRadius(0), UseAeroCaptionButtons = false
            });
            try { Icon = BitmapFrame.Create(new Uri(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "clock.ico"))); }
            catch { }
            Content = root;
            root.Background = Background;
            root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(48) });
            root.RowDefinitions.Add(new RowDefinition());
            root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(24) });

            toolbar.Margin = new Thickness(20, 6, 12, 0);
            toolbar.ColumnDefinitions.Add(new ColumnDefinition());
            toolbar.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var title = new TextBlock
            {
                Text = "F L I P   C L O C K", FontSize = 11, Foreground = Brush("#77777F"),
                VerticalAlignment = VerticalAlignment.Center, IsHitTestVisible = false
            };
            toolbar.Children.Add(title);
            var controls = new StackPanel { Orientation = Orientation.Horizontal };
            Grid.SetColumn(controls, 1); toolbar.Children.Add(controls);
            pinButton = ToolButton("\uE718", "置顶 / 取消置顶（P）", delegate { TogglePin(); });
            controls.Children.Add(pinButton);
            controls.Children.Add(ToolButton("\uE713", "设置（右键也可打开）", delegate { OpenMenu(); }));
            controls.Children.Add(ToolButton("\uE740", "全屏 / 退出全屏（F11 / 双击）", delegate { ToggleFullScreen(); }));
            controls.Children.Add(ToolButton("\uE921", "最小化", delegate { WindowState = WindowState.Minimized; }));
            controls.Children.Add(ToolButton("\uE8BB", "关闭", delegate { Close(); }));
            root.Children.Add(toolbar);

            var design = new Grid { Width = 1000, Height = 390 };
            design.RowDefinitions.Add(new RowDefinition { Height = new GridLength(65) });
            design.RowDefinitions.Add(new RowDefinition { Height = new GridLength(250) });
            design.RowDefinitions.Add(new RowDefinition { Height = new GridLength(75) });
            dateLabel.FontFamily = new FontFamily("Microsoft YaHei UI"); dateLabel.FontSize = 23;
            dateLabel.Foreground = Brush("#A4A4AB"); dateLabel.HorizontalAlignment = HorizontalAlignment.Center;
            dateLabel.VerticalAlignment = VerticalAlignment.Center;
            design.Children.Add(dateLabel);
            hours.Margin = minutes.Margin = seconds.Margin = new Thickness(13, 0, 13, 0);
            cards.Children.Add(hours); cards.Children.Add(minutes); cards.Children.Add(seconds);
            Grid.SetRow(cards, 1); design.Children.Add(cards);
            periodLabel.FontSize = 17; periodLabel.Foreground = Brush("#888890");
            periodLabel.HorizontalAlignment = HorizontalAlignment.Right; periodLabel.VerticalAlignment = VerticalAlignment.Bottom;
            periodLabel.Margin = new Thickness(0, 0, 48, 10);
            Grid.SetRow(periodLabel, 0); design.Children.Add(periodLabel);
            quoteLabel.FontFamily = new FontFamily("Microsoft YaHei UI"); quoteLabel.FontSize = 20;
            quoteLabel.Foreground = Brush("#777780"); quoteLabel.HorizontalAlignment = HorizontalAlignment.Center;
            quoteLabel.VerticalAlignment = VerticalAlignment.Center; quoteLabel.MaxWidth = 930;
            quoteLabel.TextTrimming = TextTrimming.CharacterEllipsis;
            Grid.SetRow(quoteLabel, 2); design.Children.Add(quoteLabel);
            clockView = new Viewbox { Child = design, Margin = new Thickness(20, 0, 20, 0), Stretch = Stretch.Uniform };
            agenda = new AgendaPanel(settings, delegate { ApplyPreferences(); }, ConfigureAgenda);
            hotspots = new HotspotPanel(settings, ConfigureHotspotDirections);
            hotspots.Resources[typeof(System.Windows.Controls.Primitives.ScrollBar)] = agenda.Resources[typeof(System.Windows.Controls.Primitives.ScrollBar)];
            infoHost.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); infoHost.RowDefinitions.Add(new RowDefinition());
            agendaTab = InfoTabButton("日程", "agenda"); hotspotTab = InfoTabButton("X 热点", "hotspots");
            infoTabs.Children.Add(agendaTab); infoTabs.Children.Add(hotspotTab); infoTabs.Margin = new Thickness(0, 0, 0, 10);
            infoHost.Children.Add(infoTabs); Grid.SetRow(infoContent, 1); infoHost.Children.Add(infoContent);
            infoContent.Children.Add(agenda); infoContent.Children.Add(hotspots);
            workspace.Children.Add(clockView); workspace.Children.Add(infoHost);
            Grid.SetRow(workspace, 1); root.Children.Add(workspace);
            SizeChanged += delegate { UpdateAgendaLayout(); };

            BuildMenu();
            root.MouseRightButtonUp += delegate(object sender, MouseButtonEventArgs e) { OpenMenu(); e.Handled = true; };
            root.MouseLeftButtonDown += delegate(object sender, MouseButtonEventArgs e)
            {
                if (e.ClickCount == 2) { ToggleFullScreen(); e.Handled = true; }
                else if (!fullScreen && e.ButtonState == MouseButtonState.Pressed)
                {
                    try { DragMove(); } catch (InvalidOperationException) { }
                }
            };
            MouseMove += delegate { lastMouseMove = DateTime.UtcNow; ShowToolbar(true); };
            MouseLeave += delegate { if (!menu.IsOpen) ShowToolbar(false); };
            PreviewKeyDown += OnKey;
            Loaded += delegate
            {
                ApplyPreferences(); Tick(false); ShowToolbar(true); lastMouseMove = DateTime.UtcNow;
                if (!testMode && settings.AgendaEnabled) agenda.Start();
                if (!testMode && settings.HotspotsEnabled) hotspots.Start();
                ticker.Interval = TimeSpan.FromMilliseconds(100);
                ticker.Tick += delegate { Tick(settings.Animation); }; ticker.Start();
                idle.Interval = TimeSpan.FromMilliseconds(500);
                idle.Tick += delegate
                {
                    if (!menu.IsOpen && DateTime.UtcNow.Subtract(lastMouseMove).TotalSeconds > 2.5) ShowToolbar(false);
                };
                idle.Start();
            };
            Closing += delegate
            {
                ticker.Stop(); idle.Stop(); agenda.Stop(); hotspots.Stop();
                if (testMode) return;
                if (fullScreen) StoreBounds(beforeFullScreen);
                else StoreBounds(WindowState == WindowState.Normal ? new Rect(Left, Top, Width, Height) : RestoreBounds);
                TrySave();
            };
        }

        static double Clamp(double value, double minimum, double maximum)
        { return double.IsNaN(value) || double.IsInfinity(value) ? minimum : Math.Max(minimum, Math.Min(value, maximum)); }

        void StoreBounds(Rect rect)
        {
            if (rect.IsEmpty) return;
            settings.Width = rect.Width; settings.Height = rect.Height; settings.Left = rect.Left; settings.Top = rect.Top;
        }

        void TrySave()
        {
            try { settings.Save(settingsPath); }
            catch (Exception ex) { App.Log("Save preferences: " + ex.Message); }
        }

        Button ToolButton(string glyph, string tooltip, Action action)
        {
            var button = new Button
            {
                Content = glyph, ToolTip = tooltip, Width = 36, Height = 32, FontSize = 14,
                FontFamily = new FontFamily("Segoe MDL2 Assets"), Foreground = Brush("#A8A8B0"),
                Background = Brushes.Transparent, BorderThickness = new Thickness(0), Cursor = Cursors.Hand,
                Focusable = false, Margin = new Thickness(2, 0, 2, 0)
            };
            var template = new ControlTemplate(typeof(Button));
            var border = new FrameworkElementFactory(typeof(Border));
            border.Name = "hover"; border.SetValue(Border.CornerRadiusProperty, new CornerRadius(8));
            border.SetValue(Border.BackgroundProperty, Brushes.Transparent);
            var content = new FrameworkElementFactory(typeof(ContentPresenter));
            content.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
            content.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
            border.AppendChild(content); template.VisualTree = border;
            var trigger = new Trigger { Property = IsMouseOverProperty, Value = true };
            trigger.Setters.Add(new Setter(Border.BackgroundProperty, Brush("#28282D"), "hover"));
            template.Triggers.Add(trigger); button.Template = template;
            button.Click += delegate { action(); }; return button;
        }

        Button InfoTabButton(string text, string tab)
        {
            var button = new Button { Content = text, Background = Brush("#24242A"), Foreground = Brush("#DADAE2"), BorderThickness = new Thickness(0), Padding = new Thickness(17, 6, 17, 6), Margin = new Thickness(0, 0, 6, 0), FontSize = 12, Cursor = Cursors.Hand };
            button.Click += delegate { settings.InfoTab = tab; ApplyPreferences(); }; return button;
        }

        void BuildMenu()
        {
            menu.Background = Brush("#232327"); menu.Foreground = Brush("#EEEEF1");
            menu.BorderBrush = Brush("#3B3B43"); menu.Padding = new Thickness(5);
            AddOption("置顶显示     P", "pin", delegate { TogglePin(); });
            AddOption("显示秒数     S", "seconds", delegate { settings.Seconds = !settings.Seconds; ApplyPreferences(); });
            AddOption("显示日期     D", "date", delegate { settings.Date = !settings.Date; ApplyPreferences(); });
            AddOption("12 小时制", "hour12", delegate { settings.Hour12 = !settings.Hour12; ApplyPreferences(); });
            AddOption("翻页动画", "animation", delegate { settings.Animation = !settings.Animation; ApplyPreferences(); });
            menu.Items.Add(new Separator());
            AddOption("显示 Obsidian 日程     A", "agenda", delegate { settings.AgendaEnabled = !settings.AgendaEnabled; ApplyPreferences(); });
            AddOption("显示已完成日程", "completed", delegate { settings.AgendaCompleted = !settings.AgendaCompleted; ApplyPreferences(); agenda.Refresh(); });
            AddOption("显示 X 热点     H", "hotspots", delegate { settings.HotspotsEnabled = !settings.HotspotsEnabled; ApplyPreferences(); });
            AddAction("热点关注方向（主题 / 公司）…", ConfigureHotspotDirections);
            var layoutMenu = new MenuItem { Header = "信息区布局" };
            foreach (string mode in new[] { "auto", "bottom", "side" })
            {
                string selectedMode = mode;
                var item = new MenuItem { Header = mode == "auto" ? "自动：宽窗口在右，窄窗口在下" : mode == "bottom" ? "固定在下方" : "固定在右侧", IsCheckable = true };
                item.Click += delegate { settings.AgendaLayout = selectedMode; ApplyPreferences(); };
                options["layout-" + mode] = item; layoutMenu.Items.Add(item);
            }
            menu.Items.Add(layoutMenu);
            AddAction("设置 Obsidian 日程来源…", ConfigureAgenda);
            AddAction("立即刷新日程", delegate { agenda.Refresh(); });
            menu.Items.Add(new Separator());
            AddAction("修改底部文字…", EditQuote);
            AddAction("全屏 / 退出全屏     F11", ToggleFullScreen);
            AddAction("恢复默认大小与位置", ResetBounds);
            menu.Items.Add(new Separator());
            AddAction("退出", Close);
            menu.Closed += delegate { lastMouseMove = DateTime.UtcNow; };
        }

        void AddOption(string label, string key, Action action)
        {
            var item = new MenuItem { Header = label, IsCheckable = true, Padding = new Thickness(8, 6, 18, 6) };
            item.Click += delegate { action(); }; options[key] = item; menu.Items.Add(item);
        }
        void AddAction(string label, Action action)
        {
            var item = new MenuItem { Header = label, Padding = new Thickness(8, 6, 18, 6) };
            item.Click += delegate { action(); }; menu.Items.Add(item);
        }
        void OpenMenu() { ShowToolbar(true); menu.PlacementTarget = root; menu.IsOpen = true; }
        void ShowToolbar(bool show)
        {
            toolbar.IsHitTestVisible = show;
            toolbar.BeginAnimation(OpacityProperty, new DoubleAnimation(show ? 1 : 0, TimeSpan.FromMilliseconds(180)));
        }
        void TogglePin() { settings.Pinned = !settings.Pinned; ApplyPreferences(); }

        void ApplyPreferences()
        {
            Topmost = settings.Pinned;
            seconds.Visibility = settings.Seconds ? Visibility.Visible : Visibility.Collapsed;
            dateLabel.Visibility = settings.Date ? Visibility.Visible : Visibility.Hidden;
            periodLabel.Visibility = settings.Hour12 ? Visibility.Visible : Visibility.Hidden;
            quoteLabel.Text = settings.Quote ?? "";
            pinButton.Foreground = settings.Pinned ? Brush("#EACD96") : Brush("#A8A8B0");
            options["pin"].IsChecked = settings.Pinned;
            options["seconds"].IsChecked = settings.Seconds;
            options["date"].IsChecked = settings.Date;
            options["hour12"].IsChecked = settings.Hour12;
            options["animation"].IsChecked = settings.Animation;
            options["agenda"].IsChecked = settings.AgendaEnabled;
            options["completed"].IsChecked = settings.AgendaCompleted;
            options["hotspots"].IsChecked = settings.HotspotsEnabled;
            foreach (string mode in new[] { "auto", "bottom", "side" }) options["layout-" + mode].IsChecked = settings.AgendaLayout == mode;
            MinHeight = settings.AgendaEnabled || settings.HotspotsEnabled ? 520 : 245;
            UpdateAgendaLayout(); agenda.Apply(); hotspots.Apply();
            if (!testMode)
            {
                if (settings.AgendaEnabled) agenda.Start(); else agenda.Stop();
                if (settings.HotspotsEnabled) hotspots.Start(); else hotspots.Stop();
            }
            Tick(false);
            if (!testMode) TrySave();
        }

        void UpdateAgendaLayout()
        {
            if (agenda == null || hotspots == null || clockView == null) return;
            bool side = settings.AgendaLayout == "side" || (settings.AgendaLayout == "auto" && ActualWidth >= 1120);
            bool any = settings.AgendaEnabled || settings.HotspotsEnabled;
            bool expanded = side && ActualWidth >= 1540 && settings.AgendaEnabled && settings.HotspotsEnabled;
            string fingerprint = side + "|" + expanded + "|" + settings.AgendaEnabled + "|" + settings.HotspotsEnabled + "|" + settings.InfoTab;
            if (fingerprint == layoutFingerprint) return;
            layoutFingerprint = fingerprint;
            workspace.Tag = any ? side ? "side" : "bottom" : "off";
            workspace.RowDefinitions.Clear(); workspace.ColumnDefinitions.Clear();
            Grid.SetRow(clockView, 0); Grid.SetColumn(clockView, 0); Grid.SetRow(infoHost, 0); Grid.SetColumn(infoHost, 0);
            infoHost.Visibility = any ? Visibility.Visible : Visibility.Collapsed;
            infoContent.ColumnDefinitions.Clear(); Grid.SetColumn(agenda, 0); Grid.SetColumn(hotspots, 0);
            bool showAgenda = settings.AgendaEnabled && (expanded || !settings.HotspotsEnabled || settings.InfoTab == "agenda");
            agenda.Visibility = showAgenda ? Visibility.Visible : Visibility.Collapsed;
            hotspots.Visibility = settings.HotspotsEnabled && (expanded || !showAgenda) ? Visibility.Visible : Visibility.Collapsed;
            infoTabs.Visibility = !expanded && settings.AgendaEnabled && settings.HotspotsEnabled ? Visibility.Visible : Visibility.Collapsed;
            agendaTab.Background = Brush(settings.InfoTab == "agenda" ? "#DEDEE5" : "#24242A");
            agendaTab.Foreground = Brush(settings.InfoTab == "agenda" ? "#17171B" : "#DADAE2");
            hotspotTab.Background = Brush(settings.InfoTab == "hotspots" ? "#DEDEE5" : "#24242A");
            hotspotTab.Foreground = Brush(settings.InfoTab == "hotspots" ? "#17171B" : "#DADAE2");
            agenda.Margin = hotspots.Margin = new Thickness(0);
            if (expanded)
            {
                infoContent.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(.8, GridUnitType.Star), MinWidth = 275 });
                infoContent.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1.2, GridUnitType.Star), MinWidth = 345 });
                Grid.SetColumn(hotspots, 1); agenda.Margin = new Thickness(0, 0, 12, 0);
            }
            if (!any) return;
            if (side)
            {
                workspace.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                workspace.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(expanded ? 1.1 : 0.57, GridUnitType.Star), MinWidth = expanded ? 640 : 345 });
                Grid.SetColumn(infoHost, 1); infoHost.Margin = new Thickness(0, 12, 24, 4);
            }
            else
            {
                workspace.RowDefinitions.Add(new RowDefinition { Height = new GridLength(settings.HotspotsEnabled ? .8 : 1.15, GridUnitType.Star), MinHeight = 150 });
                workspace.RowDefinitions.Add(new RowDefinition { Height = new GridLength(settings.HotspotsEnabled ? 1.2 : 1, GridUnitType.Star), MinHeight = 225 });
                Grid.SetRow(infoHost, 1); infoHost.Margin = new Thickness(28, 8, 28, 0);
            }
            agenda.SetSideLayout(side);
        }

        void ConfigureHotspotDirections()
        { CreateHotspotDirectionsDialog().ShowDialog(); }

        public Window CreateHotspotDirectionsDialog()
        {
            var dialog = new Window { Title = "热点关注方向", Owner = this, Width = 760, Height = 680, MinWidth = 560, MinHeight = 480, MaxHeight = SystemParameters.WorkArea.Height, WindowStartupLocation = WindowStartupLocation.CenterOwner, Background = Brush("#202024"), Foreground = Brushes.White, ShowInTaskbar = false };
            var content = new Grid { Margin = new Thickness(24) };
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); content.RowDefinitions.Add(new RowDefinition()); content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var header = new StackPanel();
            header.Children.Add(new TextBlock { Text = "关注主题，也可以直接关注公司与模型", FontSize = 19, Margin = new Thickness(0, 0, 0, 8) });
            header.Children.Add(new TextBlock { Text = "可多选，不限3个；任一选中方向都可入选。每轮共10条，兼顾并轮换覆盖。", TextWrapping = TextWrapping.Wrap, FontSize = 12, Foreground = Brush("#A5A5B2"), Margin = new Thickness(0, 0, 0, 14) });
            header.Children.Add(new TextBlock { Text = "搜索公司、模型或主题", FontSize = 12, Foreground = Brush("#BFBFCA"), Margin = new Thickness(0, 0, 0, 6) });
            var search = new TextBox { FontSize = 14, Padding = new Thickness(9, 6, 9, 6), Background = Brush("#2B2B32"), Foreground = Brushes.White, BorderBrush = Brush("#45454F"), Margin = new Thickness(0, 0, 0, 14) };
            header.Children.Add(search); content.Children.Add(header);
            var choices = new StackPanel();
            var boxes = new List<CheckBox>();
            var groups = new List<Tuple<TextBlock, System.Windows.Controls.Primitives.UniformGrid>>();
            foreach (var group in HotspotTopics.All.GroupBy(x => x.Group).OrderBy(g => g.Key == "公司与模型" ? 0 : 1))
            {
                var heading = new TextBlock { Text = group.Key + " · " + group.Count(), Foreground = Brush("#D5BC8F"), FontSize = 15, Margin = new Thickness(0, 12, 0, 8) };
                var grid = new System.Windows.Controls.Primitives.UniformGrid { Columns = 2 };
                foreach (var topic in group)
                {
                    var box = new CheckBox { Content = new TextBlock { Text = topic.Label, TextWrapping = TextWrapping.Wrap }, Tag = topic.Id, ToolTip = topic.Label, IsChecked = settings.HotspotDirections.Contains(topic.Id), Foreground = Brush("#E0E0E8"), FontSize = 13, Margin = new Thickness(0, 8, 10, 8), VerticalContentAlignment = VerticalAlignment.Center };
                    boxes.Add(box); grid.Children.Add(box);
                }
                groups.Add(Tuple.Create(heading, grid)); choices.Children.Add(heading); choices.Children.Add(grid);
            }
            var empty = new TextBlock { Text = "没有匹配的方向，试试公司名或模型名。", Foreground = Brush("#A5A5B2"), Margin = new Thickness(0, 16, 0, 16), Visibility = Visibility.Collapsed }; choices.Children.Add(empty);
            var scroll = new ScrollViewer { Content = choices, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Padding = new Thickness(0, 0, 8, 0) };
            dialog.Resources[typeof(System.Windows.Controls.Primitives.ScrollBar)] = agenda.Resources[typeof(System.Windows.Controls.Primitives.ScrollBar)];
            var navigation = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 6) };
            foreach (var group in groups)
            {
                var targetHeading = group.Item1;
                var jump = new Button { Content = targetHeading.Text, Padding = new Thickness(10, 5, 10, 5), Margin = new Thickness(0, 0, 10, 0), Background = Brush("#303038"), Foreground = Brush("#D5BC8F"), BorderThickness = new Thickness(0) };
                jump.Click += delegate { search.Text = ""; choices.UpdateLayout(); targetHeading.BringIntoView(); };
                navigation.Children.Add(jump);
            }
            header.Children.Add(navigation);
            search.TextChanged += delegate
            {
                string query = search.Text.Trim();
                foreach (var box in boxes)
                {
                    var topic = HotspotTopics.All.First(x => x.Id == (string)box.Tag);
                    box.Visibility = (topic.Label + " " + topic.Id + " " + topic.Query).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0 ? Visibility.Visible : Visibility.Collapsed;
                }
                foreach (var group in groups) group.Item1.Visibility = group.Item2.Children.Cast<CheckBox>().Any(b => b.Visibility == Visibility.Visible) ? Visibility.Visible : Visibility.Collapsed;
                empty.Visibility = boxes.Any(b => b.Visibility == Visibility.Visible) ? Visibility.Collapsed : Visibility.Visible;
                scroll.ScrollToTop();
            };
            var footer = new StackPanel(); var selected = new TextBlock { Foreground = Brush("#C8B594"), Margin = new Thickness(0, 5, 0, 18) }; footer.Children.Add(selected);
            var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            var cancel = new Button { Content = "取消", Width = 75, Height = 30, IsCancel = true };
            var save = new Button { Content = "保存方向", Width = 95, Height = 30, IsDefault = true, Margin = new Thickness(10, 0, 0, 0) };
            Action update = delegate
            {
                int total = boxes.Count(b => b.IsChecked == true); selected.Text = "已选 " + total + " 个方向 · 保存后立即筛选现有内容，下一轮按新选择采集";
                save.IsEnabled = total >= 1;
            };
            foreach (var box in boxes) { box.Checked += delegate { update(); }; box.Unchecked += delegate { update(); }; }
            save.Click += delegate
            {
                var chosen = boxes.Where(b => b.IsChecked == true).Select(b => (string)b.Tag).ToList();
                if (!HotspotTopics.Valid(chosen)) return;
                settings.HotspotDirections = chosen; settings.InfoTab = "hotspots"; settings.HotspotsEnabled = false; ApplyPreferences(); dialog.DialogResult = true;
            };
            var clear = new Button { Content = "清空选择", Width = 85, Height = 30, Margin = new Thickness(0, 0, 16, 0) };
            clear.Click += delegate { foreach (var box in boxes) box.IsChecked = false; };
            actions.Children.Add(clear); actions.Children.Add(cancel); actions.Children.Add(save); footer.Children.Add(actions);
            Grid.SetRow(scroll, 1); content.Children.Add(scroll); Grid.SetRow(footer, 2); content.Children.Add(footer); dialog.Content = content; update(); return dialog;
        }

        void ConfigureAgenda()
        {
            var dialog = new Window
            {
                Title = "Obsidian 日程来源", Owner = this, Width = 540, Height = 330,
                ResizeMode = ResizeMode.NoResize, WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = Brush("#202024"), Foreground = Brushes.White, ShowInTaskbar = false
            };
            var panel = new StackPanel { Margin = new Thickness(22) };
            panel.Children.Add(new TextBlock { Text = "Obsidian 库目录", Margin = new Thickness(0, 0, 0, 7) });
            var vault = new TextBox { Text = settings.ObsidianVault, Padding = new Thickness(7), FontSize = 14 }; panel.Children.Add(vault);
            panel.Children.Add(new TextBlock { Text = "日常记录目录（相对于库目录）", Margin = new Thickness(0, 15, 0, 7) });
            var folder = new TextBox { Text = settings.ScheduleFolder, Padding = new Thickness(7), FontSize = 14 }; panel.Children.Add(folder);
            panel.Children.Add(new TextBlock { Text = "读取：年份 / 年份年月份月.md 中对应日期下的待办。\n每15秒自动刷新，点击日程可打开原记录。", Foreground = Brush("#AAAAB4"), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 14, 0, 0) });
            var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 20, 0, 0) };
            var cancel = new Button { Content = "取消", Width = 70, Height = 28, IsCancel = true };
            var save = new Button { Content = "保存", Width = 70, Height = 28, IsDefault = true, Margin = new Thickness(10, 0, 0, 0) };
            save.Click += delegate
            {
                try
                {
                    string resolved = AgendaReader.ResolveFolder(vault.Text.Trim(), folder.Text.Trim());
                    if (!Directory.Exists(resolved)) { MessageBox.Show(dialog, "找不到这个日程目录，请检查路径。", "日程来源"); return; }
                    settings.ObsidianVault = Path.GetFullPath(vault.Text.Trim()); settings.ScheduleFolder = folder.Text.Trim();
                    ApplyPreferences(); agenda.Refresh(); dialog.DialogResult = true;
                }
                catch (Exception ex) { MessageBox.Show(dialog, ex.Message, "日程来源"); }
            };
            actions.Children.Add(cancel); actions.Children.Add(save); panel.Children.Add(actions); dialog.Content = panel; dialog.ShowDialog();
        }

        void Tick(bool animate)
        {
            DateTime now = fixedTime ?? DateTime.Now;
            int hour = settings.Hour12 ? ((now.Hour + 11) % 12 + 1) : now.Hour;
            hours.SetValue(hour.ToString("00"), animate);
            minutes.SetValue(now.Minute.ToString("00"), animate);
            seconds.SetValue(now.Second.ToString("00"), animate && settings.Seconds);
            string[] weekdays = { "星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六" };
            dateLabel.Text = now.ToString("yyyy年M月d日", CultureInfo.InvariantCulture) + "   " + weekdays[(int)now.DayOfWeek];
            periodLabel.Text = now.Hour < 12 ? "AM" : "PM";
        }

        void ToggleFullScreen()
        {
            if (!fullScreen)
            {
                beforeFullScreen = WindowState == WindowState.Normal ? new Rect(Left, Top, Width, Height) : RestoreBounds;
                previousState = WindowState; WindowState = WindowState.Normal;
                WindowChrome.SetWindowChrome(this, null);
                ResizeMode = ResizeMode.NoResize;
                fullScreen = true; WindowState = WindowState.Maximized;
            }
            else
            {
                fullScreen = false; WindowState = WindowState.Normal; ResizeMode = ResizeMode.CanResize;
                WindowChrome.SetWindowChrome(this, new WindowChrome
                {
                    CaptionHeight = 0, ResizeBorderThickness = new Thickness(7),
                    GlassFrameThickness = new Thickness(0), CornerRadius = new CornerRadius(0), UseAeroCaptionButtons = false
                });
                Left = beforeFullScreen.Left; Top = beforeFullScreen.Top;
                Width = beforeFullScreen.Width; Height = beforeFullScreen.Height;
                if (previousState == WindowState.Maximized) WindowState = WindowState.Maximized;
            }
        }

        void ResetBounds()
        {
            if (fullScreen) ToggleFullScreen(); WindowState = WindowState.Normal;
            Width = settings.AgendaEnabled ? 1000 : 960; Height = settings.AgendaEnabled ? 640 : 440;
            Left = SystemParameters.WorkArea.Left + Math.Max(0, (SystemParameters.WorkArea.Width - Width) / 2);
            Top = SystemParameters.WorkArea.Top + Math.Max(0, (SystemParameters.WorkArea.Height - Height) / 2);
        }

        void OnKey(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.F11 || e.Key == Key.F) ToggleFullScreen();
            else if (e.Key == Key.Escape) { if (fullScreen) ToggleFullScreen(); else menu.IsOpen = false; }
            else if (e.Key == Key.P) TogglePin();
            else if (e.Key == Key.S) { settings.Seconds = !settings.Seconds; ApplyPreferences(); }
            else if (e.Key == Key.D) { settings.Date = !settings.Date; ApplyPreferences(); }
            else if (e.Key == Key.A) { settings.AgendaEnabled = !settings.AgendaEnabled; ApplyPreferences(); }
            else if (e.Key == Key.H) { settings.HotspotsEnabled = !settings.HotspotsEnabled; ApplyPreferences(); }
            else return;
            e.Handled = true;
        }

        void EditQuote()
        {
            var dialog = new Window
            {
                Title = "底部文字", Owner = this, Width = 430, Height = 185,
                ResizeMode = ResizeMode.NoResize, WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = Brush("#202024"), Foreground = Brushes.White, ShowInTaskbar = false
            };
            var panel = new StackPanel { Margin = new Thickness(20) };
            panel.Children.Add(new TextBlock { Text = "写一句喜欢的话（留空即可隐藏）", Margin = new Thickness(0, 0, 0, 12) });
            var input = new TextBox { Text = settings.Quote ?? "", MaxLength = 60, FontSize = 16, Padding = new Thickness(7) };
            panel.Children.Add(input);
            var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 14, 0, 0) };
            var cancel = new Button { Content = "取消", Width = 68, Height = 28, IsCancel = true };
            var save = new Button { Content = "保存", Width = 68, Height = 28, Margin = new Thickness(10, 0, 0, 0), IsDefault = true };
            save.Click += delegate { settings.Quote = input.Text.Trim(); ApplyPreferences(); dialog.DialogResult = true; };
            buttons.Children.Add(cancel); buttons.Children.Add(save); panel.Children.Add(buttons);
            dialog.Content = panel; dialog.Loaded += delegate { input.Focus(); input.SelectAll(); }; dialog.ShowDialog();
        }

        public void RenderPreview(string path, bool example, string tab = null)
        {
            ticker.Stop(); idle.Stop(); fixedTime = example ? new DateTime(2026, 11, 3, 9, 24, 35) : DateTime.Now;
            if (tab == "agenda" || tab == "hotspots") settings.InfoTab = tab;
            settings.Hour12 = false; settings.Seconds = true; settings.Date = true; ApplyPreferences();
            toolbar.BeginAnimation(OpacityProperty, null); toolbar.Opacity = 0;
            if (example) hotspots.Preview(HotspotPanel.Example()); else hotspots.Refresh();
            root.UpdateLayout();
            var bitmap = new RenderTargetBitmap((int)Math.Ceiling(root.ActualWidth), (int)Math.Ceiling(root.ActualHeight), 96, 96, PixelFormats.Pbgra32);
            bitmap.Render(root);
            var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            using (var stream = File.Create(path)) encoder.Save(stream);
        }

        public void RenderDirectionsPreview(string path)
        {
            var dialog = CreateHotspotDirectionsDialog();
            dialog.ShowActivated = false; dialog.WindowStartupLocation = WindowStartupLocation.Manual; dialog.Left = -20000; dialog.Top = -20000; dialog.ShowInTaskbar = false;
            dialog.Show(); dialog.UpdateLayout();
            var panel = (FrameworkElement)dialog.Content;
            var bitmap = new RenderTargetBitmap((int)Math.Ceiling(panel.ActualWidth + 48), (int)Math.Ceiling(panel.ActualHeight + 48), 96, 96, PixelFormats.Pbgra32);
            var visual = new DrawingVisual();
            using (var drawing = visual.RenderOpen()) { drawing.DrawRectangle(Brush("#202024"), null, new Rect(0, 0, bitmap.PixelWidth, bitmap.PixelHeight)); drawing.DrawRectangle(new VisualBrush(panel), null, new Rect(24, 24, panel.ActualWidth, panel.ActualHeight)); }
            bitmap.Render(visual); var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
            using (var stream = File.Create(path)) encoder.Save(stream); dialog.Close();
        }

        public void SetPreviewAgenda(int days, bool sample)
        {
            settings.AgendaDays = AgendaReader.NormalizeDays(days);
            DateTime today = sample ? new DateTime(2026, 11, 3) : DateTime.Today;
            AgendaResult result;
            if (sample)
            {
                string text = "# 2026年11月3日 星期二\n- [ ] 09:30 课题组例会，整理本周研究进展\n- [ ] 14:00 修改论文图表与说明\n- [ ] 整理报销材料\n# 2026年11月4日 星期三\n- [ ] 10:00 核对观测数据\n- [ ] 阅读两篇参考文献\n# 2026年11月5日 星期四\n- [ ] 15:00 项目进展讨论\n";
                var parsed = AgendaReader.Parse(text, "layout-example.md");
                result = new AgendaResult(); foreach (DateTime date in AgendaReader.Dates(today, settings.AgendaDays)) result.Days.Add(parsed.ContainsKey(date) ? parsed[date] : new AgendaDay { Date = date });
            }
            else result = AgendaReader.Read(settings.ObsidianVault, settings.ScheduleFolder, today, settings.AgendaDays);
            agenda.Preview(result, today, sample); UpdateAgendaLayout();
        }

        public void RunChecks(string reportPath)
        {
            settings.AgendaEnabled = true; settings.HotspotsEnabled = true; ApplyPreferences();
            var passed = new List<string>();
            Action<bool, string> check = delegate(bool ok, string name) { if (!ok) throw new Exception("Check failed: " + name); passed.Add(name); };
            ticker.Stop(); idle.Stop(); agenda.Stop(); hotspots.Stop();
            fixedTime = new DateTime(2026, 12, 31, 23, 59, 59); Tick(false);
            check(hours.Value == "23" && minutes.Value == "59" && seconds.Value == "59", "24-hour clock before midnight");
            fixedTime = fixedTime.Value.AddSeconds(1); Tick(false);
            check(hours.Value == "00" && minutes.Value == "00" && seconds.Value == "00" && dateLabel.Text.Contains("2027年1月1日"), "midnight changes time and date together");
            settings.Hour12 = true; ApplyPreferences();
            check(hours.Value == "12" && periodLabel.Text == "AM", "12-hour midnight is 12 AM");
            fixedTime = new DateTime(2026, 11, 2, 12, 0, 0); Tick(false);
            check(hours.Value == "12" && periodLabel.Text == "PM", "12-hour noon is 12 PM");
            settings.Seconds = false; settings.Date = false; ApplyPreferences();
            check(seconds.Visibility == Visibility.Collapsed && dateLabel.Visibility == Visibility.Hidden, "seconds and date toggle");
            settings.Pinned = false; TogglePin(); check(Topmost, "always-on-top toggle"); TogglePin();
            Rect oldBounds = new Rect(Left, Top, Width, Height); ToggleFullScreen();
            check(fullScreen && ResizeMode == ResizeMode.NoResize, "fullscreen entry"); ToggleFullScreen();
            check(!fullScreen && Math.Abs(Width - oldBounds.Width) < 1 && Math.Abs(Height - oldBounds.Height) < 1, "fullscreen restores window size");
            settings.Quote = "测试文字"; settings.Save(settingsPath);
            Preferences reloaded = Preferences.Load(settingsPath);
            check(reloaded.Quote == "测试文字" && !reloaded.Seconds && reloaded.Hour12, "preferences round-trip");
            settings.AgendaEnabled = true; settings.AgendaLayout = "auto"; Width = 1280; UpdateLayout(); UpdateAgendaLayout();
            check((string)workspace.Tag == "side", "wide clock uses agenda sidebar");
            Width = 960; UpdateLayout(); UpdateAgendaLayout();
            check((string)workspace.Tag == "bottom", "narrow clock uses bottom agenda");
            settings.InfoTab = "hotspots"; ApplyPreferences();
            check(hotspots.Visibility == Visibility.Visible && agenda.Visibility == Visibility.Collapsed, "compact layout switches to hotspots tab");
            settings.InfoTab = "agenda"; ApplyPreferences();
            check(agenda.Visibility == Visibility.Visible && hotspots.Visibility == Visibility.Collapsed, "agenda tab remains available");
            Width = 1700; UpdateLayout(); UpdateAgendaLayout();
            check(agenda.Visibility == Visibility.Visible && hotspots.Visibility == Visibility.Visible, "extra-wide layout displays both information panels");
            Width = 960; UpdateLayout(); UpdateAgendaLayout();
            Window directionsDialog = CreateHotspotDirectionsDialog();
            var dialogGrid = (Grid)directionsDialog.Content;
            var directionBoxes = ((StackPanel)((ScrollViewer)dialogGrid.Children[1]).Content).Children.OfType<System.Windows.Controls.Primitives.UniformGrid>().SelectMany(g => g.Children.Cast<CheckBox>()).ToList();
            check(directionBoxes.Count == HotspotTopics.All.Count && directionBoxes.All(b => b.IsEnabled), "all theme and company directions are selectable");
            directionBoxes.First(b => (string)b.Tag == "openai").IsChecked = true;
            directionBoxes.First(b => (string)b.Tag == "minimax").IsChecked = true;
            check(directionBoxes.Count(b => b.IsChecked == true) == 5, "more than three directions can be selected");
            var directionSearch = ((StackPanel)dialogGrid.Children[0]).Children.OfType<TextBox>().Single();
            directionSearch.Text = "MiniMax";
            check(directionBoxes.Count(b => b.Visibility == Visibility.Visible) == 1 && directionBoxes.Single(b => b.Visibility == Visibility.Visible).IsChecked == true, "search finds a company without losing other selections");
            directionSearch.Text = "no-matching-topic-xyz";
            check(directionBoxes.All(b => b.Visibility == Visibility.Collapsed), "unmatched topic search shows no choices");
            directionSearch.Text = "";
            foreach (var box in directionBoxes) box.IsChecked = false;
            var saveDirection = ((StackPanel)((StackPanel)dialogGrid.Children[2]).Children[1]).Children.Cast<Button>().Last();
            check(!saveDirection.IsEnabled, "direction dialog prevents saving no selections");
            directionsDialog.Close();
            SetPreviewAgenda(3, true); root.UpdateLayout();
            check(agenda.VisibleDays == 3, "three-day agenda renders all day groups");
            SetPreviewAgenda(5, true); root.UpdateLayout();
            check(agenda.VisibleDays == 5, "five-day agenda renders all centered day groups");
            SetPreviewAgenda(1, true); root.UpdateLayout();
            check(agenda.VisibleDays == 1, "one-day agenda renders only today");
            settings.AgendaEnabled = false; settings.HotspotsEnabled = false; ApplyPreferences();
            check(agenda.Visibility == Visibility.Collapsed && (string)workspace.Tag == "off", "agenda can be hidden for clock-only mode");
            settings.AgendaEnabled = true; settings.HotspotsEnabled = true; settings.InfoTab = "agenda"; ApplyPreferences();
            fixedTime = new DateTime(2026, 11, 2, 16, 47, 35); settings.Hour12 = false; settings.Seconds = true; settings.Date = true;
            settings.Quote = "把时间，留给重要的事。"; ApplyPreferences();
            fixedTime = new DateTime(2026, 12, 31, 23, 59, 59); Tick(false);
            fixedTime = fixedTime.Value.AddSeconds(1); Tick(true);
            check(hours.Value == "00" && minutes.Value == "00" && seconds.Value == "00", "animated midnight updates all three cards");
            seconds.SetValue("01", true); seconds.SetValue("02", true);
            check(seconds.Value == "02", "rapid animation updates keep latest value");
            checkCount = passed.Count;
            File.WriteAllLines(reportPath, passed.Select(x => "PASS " + x).Concat(new[] { "Total: " + passed.Count, "Runtime: " + Environment.Version }));
        }

        public void CheckAnimationCompleted(string reportPath)
        {
            if (hours.IsAnimating || minutes.IsAnimating || seconds.IsAnimating || seconds.Value != "02")
                throw new Exception("Animations did not clean up or latest value was lost.");
            File.AppendAllText(reportPath, "PASS all animations complete and remove overlay layers\r\nFinal total: " + (checkCount + 1) + "\r\n");
        }
    }

    public static class App
    {
        static readonly string DataDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DeskBits.FlipClock");
        public static void Log(string text)
        {
            try { Directory.CreateDirectory(DataDirectory); File.AppendAllText(Path.Combine(DataDirectory, "error.log"), DateTime.Now.ToString("s") + " " + text + Environment.NewLine); }
            catch { }
        }
        [STAThread]
        public static int Main(string[] args)
        {
            bool preview = args.Length >= 2 && args[0] == "--preview";
            bool directionsPreview = args.Length >= 2 && args[0] == "--preview-directions";
            bool selfTest = args.Length >= 2 && args[0] == "--self-test";
            bool testing = preview || selfTest || directionsPreview;
            bool first;
            using (var mutex = new Mutex(true, "Local\\DeskBits.FlipClock.v1" + (testing ? ".test." + System.Diagnostics.Process.GetCurrentProcess().Id : ""), out first))
            {
                if (!first)
                {
                    foreach (var process in System.Diagnostics.Process.GetProcessesByName("DeskBits.FlipClock"))
                        if (process.Id != System.Diagnostics.Process.GetCurrentProcess().Id && process.MainWindowHandle != IntPtr.Zero)
                        { if (IsIconic(process.MainWindowHandle)) ShowWindow(process.MainWindowHandle, 9); SetForegroundWindow(process.MainWindowHandle); break; }
                    return 0;
                }
                try
                {
                    var app = new Application();
                    app.DispatcherUnhandledException += delegate(object sender, DispatcherUnhandledExceptionEventArgs e)
                    {
                        Log(e.Exception.ToString()); MessageBox.Show("时钟遇到问题，详情已保存到本地 error.log。", "翻页时钟"); app.Shutdown(1); e.Handled = true;
                    };
                    string config = testing ? Path.Combine(Path.GetTempPath(), "FlipClock-test-" + Guid.NewGuid().ToString("N") + ".json") : Path.Combine(DataDirectory, "settings.json");
                    var window = new ClockWindow(config, testing);
                    if (testing)
                    {
                        if (preview && args.Length >= 4)
                        {
                            window.Width = double.Parse(args[2], CultureInfo.InvariantCulture);
                            window.Height = double.Parse(args[3], CultureInfo.InvariantCulture);
                        }
                        window.ShowInTaskbar = false; window.ShowActivated = false;
                        window.WindowStartupLocation = WindowStartupLocation.Manual; window.Left = -20000; window.Top = -20000;
                        window.Loaded += delegate
                        {
                            window.Dispatcher.BeginInvoke(DispatcherPriority.ApplicationIdle, new Action(delegate
                            {
                                try
                                {
                                    if (selfTest)
                                    {
                                        window.RunChecks(Path.GetFullPath(args[1]));
                                        var completion = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(600) };
                                        completion.Tick += delegate
                                        {
                                            completion.Stop();
                                            try
                                            {
                                                window.CheckAnimationCompleted(args[1]);
                                                AgendaChecks.Run(Path.Combine(Path.GetDirectoryName(Path.GetFullPath(args[1])), "agenda-verification.txt"));
                                                HotspotChecks.Run(Path.Combine(Path.GetDirectoryName(Path.GetFullPath(args[1])), "hotspots-verification.txt"));
                                                app.Shutdown(0);
                                            }
                                            catch (Exception ex) { Log(ex.ToString()); File.WriteAllText(args[1] + ".error.txt", ex.ToString()); app.Shutdown(1); }
                                            finally { if (File.Exists(config)) File.Delete(config); }
                                        };
                                        completion.Start();
                                    }
                                    else
                                    {
                                        if (directionsPreview) window.RenderDirectionsPreview(Path.GetFullPath(args[1]));
                                        else
                                        {
                                            bool example = args.Length < 6 || args[5] != "live";
                                            window.SetPreviewAgenda(args.Length >= 5 ? int.Parse(args[4]) : 1, example);
                                            window.RenderPreview(Path.GetFullPath(args[1]), example, args.Length >= 7 ? args[6] : null);
                                        }
                                        app.Shutdown(0);
                                    }
                                }
                                catch (Exception ex) { Log(ex.ToString()); File.WriteAllText(args[1] + ".error.txt", ex.ToString()); app.Shutdown(1); }
                                finally { if (File.Exists(config)) File.Delete(config); }
                            }));
                        };
                    }
                    return app.Run(window);
                }
                catch (Exception ex) { Log(ex.ToString()); if (!testing) MessageBox.Show(ex.Message, "翻页时钟"); return 1; }
            }
        }
        [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr handle);
        [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool ShowWindow(IntPtr handle, int command);
        [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool IsIconic(IntPtr handle);
    }
}
