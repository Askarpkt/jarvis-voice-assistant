# «Джарвис»: приветствует при входе в Windows, говорит время, дату и погоду в Алматы,
# спрашивает, чем займёмся, слушает ответ голосом (Vosk, офлайн) и запускает нужные программы.
# Фразы из папки jarvis_voice (голос ElevenLabs) играют как mp3; если файла нет — говорит голос Павел.
# Запуск вручную: powershell -STA -ExecutionPolicy Bypass -File "%USERPROFILE%\Jarvis\jarvis.ps1" -NoDelay
param([switch]$NoDelay, [switch]$Quick)   # -Quick: без приветствия, сразу слушать команду

$ErrorActionPreference = 'SilentlyContinue'

# Чёткость на экранах с масштабом 125–150%: без этого Windows растягивает окно и оно «мылится»
Add-Type -Namespace JDpi -Name Api -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(System.IntPtr v); [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'
if (-not [JDpi.Api]::SetProcessDpiAwarenessContext([IntPtr](-4))) { [void][JDpi.Api]::SetProcessDPIAware() }   # -4 = Per-Monitor v2

# не запускать второго Джарвиса, если первый уже открыт
$created = $false
$mutex = New-Object Threading.Mutex($true, 'Local\JarvisAssistant', [ref]$created)
# если Джарвис уже открыт — повторный запуск (Ctrl+Alt+J) просит его закрыться
$closeEvt = New-Object Threading.EventWaitHandle($false, [Threading.EventResetMode]::AutoReset, 'Local\JarvisClose')
if (-not $created) { [void]$closeEvt.Set(); exit }
if (-not $NoDelay) { Start-Sleep -Seconds 15 }

$Root     = $PSScriptRoot
$VoiceDir = Join-Path $Root 'jarvis_voice'
$ListenScript = Join-Path $Root 'jarvis_listen.py'
function JLog($m){ Add-Content -LiteralPath (Join-Path $PSScriptRoot 'jarvis.log') -Encoding UTF8 -Value ((Get-Date -Format 'HH:mm:ss.fff') + "`t" + $m) }
# Python 3.12 для «мозга»: своя копия в Jarvis\python312 (uv-версия лежала в скрытой папке Claude
# и была не видна Джарвису, запущенному Windows), иначе из pyvenv.cfg, иначе любой cpython-3.12 от uv
$script:BrainPython = $null
$own = Join-Path $Root 'python312\python.exe'
if ([IO.File]::Exists($own)) { $script:BrainPython = $own }
if (-not $script:BrainPython) { try {
    $cfgLine = [IO.File]::ReadAllLines((Join-Path $Root '.venv-brain\pyvenv.cfg')) | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
    if ($cfgLine) { $cand = Join-Path ($cfgLine.Split('=', 2)[1].Trim().Trim('"')) 'python.exe'; if ([IO.File]::Exists($cand)) { $script:BrainPython = $cand } }
} catch { JLog ("pyvenv.cfg ERR " + $_.Exception.Message) } }
if (-not $script:BrainPython) {
    $cand = Get-ChildItem (Join-Path $env:APPDATA 'uv\python') -Directory -Filter 'cpython-3.12*' -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName 'python.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($cand) { $script:BrainPython = $cand }
}
JLog ("brain python: " + $script:BrainPython + "  (since process start " + [int]((Get-Date) - (Get-Process -Id $PID).StartTime).TotalMilliseconds + " ms)")
if (-not $script:BrainPython) {   # диагностика: почему не нашли
    $cfgP = Join-Path $Root '.venv-brain\pyvenv.cfg'
    JLog ("diag root=[$Root] user=[$env:USERNAME] appdata=[$env:APPDATA] cfgExists=" + [IO.File]::Exists($cfgP) + " line=[$cfgLine] cand=[$cand] ps64=" + [Environment]::Is64BitProcess + " err=[" + ($Error | Select-Object -First 3 | ForEach-Object { $_.ToString() }) -join ' | ' + "]")
}
$ListenSeconds = 60      # сколько ждать голосовую команду, прежде чем показать меню

# список программ из меню «Пуск» для команды «открой …» — обновляется раз в день
$AppsIndex = Join-Path $Root 'jarvis_apps.json'
if (-not (Test-Path $AppsIndex) -or (Get-Item $AppsIndex).LastWriteTime -lt (Get-Date).AddDays(-1)) {
    try { Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress | Set-Content $AppsIndex -Encoding UTF8 } catch {}
}
$SpeakDetails  = $false   # $true — дополнительно проговаривать время и погоду голосом Павел

# ---------- голос Павел (запасной и для времени/погоды) ----------
$voice = New-Object -ComObject SAPI.SpVoice
try {
    $cat = New-Object -ComObject SAPI.SpObjectTokenCategory
    $cat.SetId('HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices', $false)
    foreach ($t in $cat.EnumerateTokens()) { if ($t.GetDescription() -like '*Pavel*') { $voice.Voice = $t; break } }
} catch {}
$voice.Rate = 2   # чуть быстрее обычного

# ---------- речь в фоне: очередь фраз, окно не «зависает», Esc обрывает сразу ----------
Add-Type -Namespace J -Name Mci -MemberDefinition '[DllImport("winmm.dll", CharSet=CharSet.Unicode)] public static extern int mciSendString(string cmd, System.Text.StringBuilder ret, int len, System.IntPtr cb);'
function Mci([string]$cmd) { $sb = New-Object Text.StringBuilder 64; [void][J.Mci]::mciSendString($cmd, $sb, 64, [IntPtr]::Zero); $sb.ToString() }
$script:speechQ  = New-Object Collections.Queue
$script:speaking = $null      # 'clip' | 'tts' | $null

# сказать фразу: mp3-запись голосом Джарвиса, если её нет — голосом Павел
function Speak([string]$clip, [string]$fallback) { $script:speechQ.Enqueue(@($clip, $fallback)) }
function Say([string]$text) { $script:speechQ.Enqueue(@('', $text)) }
# выполнить действие, когда всё сказанное до этого закончится
function Then([scriptblock]$action) { $script:speechQ.Enqueue($action) }
function Stop-Speech {
    $script:speechQ.Clear()
    [void](Mci 'stop jv'); [void](Mci 'close jv')
    try { [void]$voice.Speak('', 2) } catch {}       # 2 = прервать речь Павла
    $script:speaking = $null
}
function Step-Speech {
    if ($script:speaking -eq 'clip') {
        if ((Mci 'status jv mode') -eq 'playing') { return }
        [void](Mci 'close jv'); $script:speaking = $null
    } elseif ($script:speaking -eq 'tts') {
        if ($voice.Status.RunningState -eq 2) { return }
        $script:speaking = $null
    }
    while (-not $script:speaking -and $script:speechQ.Count -gt 0) {
        $item = $script:speechQ.Dequeue()
        if ($item -is [scriptblock]) { & $item; continue }
        $f = if ($item[0]) { Join-Path $VoiceDir "$($item[0]).mp3" } else { '' }
        if ($f -and (Test-Path -LiteralPath $f)) {
            [void](Mci "open `"$f`" type mpegvideo alias jv"); [void](Mci 'play jv')
            $script:speaking = 'clip'
        } elseif ($item[1]) {
            [void]$voice.Speak($item[1], 1)            # 1 = асинхронно
            $script:speaking = 'tts'
        }
    }
}

# ---------- время ----------
$now = Get-Date
$ru  = [Globalization.CultureInfo]'ru-RU'
$h   = $now.Hour
if     ($h -lt 5)  { $part = 'night';   $hello = 'Доброй ночи' }
elseif ($h -lt 12) { $part = 'morning'; $hello = 'Доброе утро' }
elseif ($h -lt 18) { $part = 'day';     $hello = 'Добрый день' }
else               { $part = 'evening'; $hello = 'Добрый вечер' }
$timeText = "Сейчас {0}, {1}, {2}." -f $now.ToString('H:mm'), $now.ToString('dddd', $ru), $now.ToString('d MMMM', $ru)

# ---------- погода (Open-Meteo, Алматы) ----------
function Get-Deg([int]$n) {
    $a = [math]::Abs($n); $m10 = $a % 10; $m100 = $a % 100
    $w = if ($m10 -eq 1 -and $m100 -ne 11) {'градус'} elseif ($m10 -in 2,3,4 -and $m100 -notin 12,13,14) {'градуса'} else {'градусов'}
    if ($n -lt 0) { "минус $a $w" } else { "$a $w" }
}
function Get-Weather {
    $url = 'https://api.open-meteo.com/v1/forecast?latitude=43.25&longitude=76.95&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min&timezone=Asia%2FAlmaty&forecast_days=1'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    for ($i = 0; $i -lt 4; $i++) {
        try {
            $w = Invoke-RestMethod -Uri $url -TimeoutSec 6 -UseBasicParsing
            $t = [int][math]::Round($w.current.temperature_2m)
            $max = [int][math]::Round($w.daily.temperature_2m_max[0]); $min = [int][math]::Round($w.daily.temperature_2m_min[0])
            $sky = switch ([int]$w.current.weather_code) {
                0 {'ясно'} 1 {'в основном ясно'} 2 {'переменная облачность'} 3 {'пасмурно'}
                {$_ -in 45,48} {'туман'} {$_ -in 51,53,55,56,57} {'морось'}
                {$_ -in 61,63,65,66,67,80,81,82} {'дождь'} {$_ -in 71,73,75,77,85,86} {'снег'}
                {$_ -in 95,96,99} {'гроза'} default {'без осадков'}
            }
            return @{ Speech = "В Алматы сейчас $(Get-Deg $t), $sky. Днём до $(Get-Deg $max), ночью до $(Get-Deg $min).";
                      Short  = "Алматы: $t°, $sky  ·  днём $max°, ночью $min°" }
        } catch { Start-Sleep -Seconds 4 }
    }
    @{ Speech = 'Погоду узнать не удалось, интернет пока недоступен.'; Short = 'Погода: нет интернета' }
}
# погода грузится в фоне и не задерживает запуск; пока ждём — показываем последнюю известную
$WeatherCache = Join-Path $Root 'weather_cache.json'
$weather = @{ Speech = ''; Short = 'Погода: загружаю…' }
try { $c = Get-Content $WeatherCache -Raw -Encoding UTF8 | ConvertFrom-Json; $weather = @{ Speech = $c.Speech; Short = $c.Short + '  (обновляю…)' } } catch {}
$wxPS = [PowerShell]::Create()
[void]$wxPS.AddScript("function Get-Deg { $((Get-Command Get-Deg).Definition) }`nfunction Get-Weather { $((Get-Command Get-Weather).Definition.Replace('$i -lt 4','$i -lt 2')) }`nGet-Weather")
$wxAsync = $wxPS.BeginInvoke()

# ---------- режимы ----------
$P = @{
    Code     = "$env:LOCALAPPDATA\Programs\Microsoft VS Code\Code.exe"
    Chrome   = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
    Telegram = "$env:APPDATA\Telegram Desktop\Telegram.exe"
    Obsidian = "$env:LOCALAPPDATA\Programs\Obsidian\Obsidian.exe"
    Miro     = "$env:LOCALAPPDATA\Programs\RealtimeBoard\Miro.exe"
    Discord  = "$env:LOCALAPPDATA\Discord\Update.exe"
    Steam    = 'C:\Program Files (x86)\Steam\steam.exe'
    Projects = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Проекты'
}
# Запуск программы полностью отдельно от Джарвиса — как будто вы кликнули ярлык в Проводнике.
# Иначе программа «цепляется» к скрытой консоли Джарвиса и падает с «EPIPE: broken pipe»,
# когда Джарвис закрывается (так было с Obsidian).
$LnkDir = Join-Path $env:TEMP 'jarvis_lnk'
New-Item -ItemType Directory -Force $LnkDir | Out-Null
$Shell = New-Object -ComObject WScript.Shell
function Run($path, $arg) {
    if ([IO.Path]::IsPathRooted($path) -and -not (Test-Path -LiteralPath $path)) { return }
    $name = [IO.Path]::GetFileNameWithoutExtension($path) + '_' + [Math]::Abs(("$arg").GetHashCode())
    $lnk  = Join-Path $LnkDir "$name.lnk"
    if (-not (Test-Path -LiteralPath $lnk)) {
        $sc = $Shell.CreateShortcut($lnk); $sc.TargetPath = $path
        if ($arg) { $sc.Arguments = $arg }
        if ([IO.Path]::IsPathRooted($path)) { $sc.WorkingDirectory = Split-Path $path }
        $sc.Save()
    }
    Start-Process explorer.exe "`"$lnk`""
}
$modes = [ordered]@{
    work   = @{ Title='Работа и код'; Icon='💻'; Sub='VS Code · Chrome · Telegram · Проекты'
                Say='Запускаю рабочее окружение, сэр. Продуктивного дня.'
                Do={ Run $P.Code; Run $P.Chrome; Run $P.Telegram; Start-Process explorer.exe "`"$($P.Projects)`"" } }
    study  = @{ Title='Учёба'; Icon='📚'; Sub='Chrome · Obsidian · Telegram'
                Say='Открываю всё для учёбы. Удачи, сэр.'
                Do={ Run $P.Chrome; Run $P.Obsidian; Run $P.Telegram } }
    studio = @{ Title='Студия'; Icon='🎬'; Sub='YouTube Studio · Claude'
                Say='Открываю студию, сэр. Удачных съёмок.'
                Do={ Run $P.Chrome 'https://studio.youtube.com'; Start-Process explorer.exe 'shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude' } }
    games  = @{ Title='Отдых и игры'; Icon='🎮'; Sub='Steam · Discord'
                Say='Отличный выбор, сэр. Запускаю Steam и Discord. Хорошего отдыха.'
                Do={ Run $P.Steam; Run $P.Discord '--processStart Discord.exe' } }
}

# ---------- окно ----------
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Джарвис" SizeToContent="WidthAndHeight" UseLayoutRounding="True" TextOptions.TextFormattingMode="Ideal" TextOptions.TextRenderingMode="Grayscale" RenderOptions.BitmapScalingMode="HighQuality" WindowStartupLocation="CenterScreen"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent" Topmost="True" ResizeMode="NoResize">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="Bd" CornerRadius="14" Background="{TemplateBinding Background}"
                    BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}"
                    Padding="{TemplateBinding Padding}" RenderTransformOrigin="0.5,0.5">
              <Border.RenderTransform><TranslateTransform x:Name="Lift" Y="0"/></Border.RenderTransform>
              <ContentPresenter HorizontalAlignment="{TemplateBinding HorizontalContentAlignment}" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="Bd" Property="BorderBrush" Value="#8038BDF8"/>
                <Setter TargetName="Bd" Property="Effect">
                  <Setter.Value><DropShadowEffect BlurRadius="22" ShadowDepth="0" Color="#38BDF8" Opacity="0.35"/></Setter.Value>
                </Setter>
                <Trigger.EnterActions>
                  <BeginStoryboard><Storyboard><DoubleAnimation Storyboard.TargetName="Lift" Storyboard.TargetProperty="Y" To="-3" Duration="0:0:0.14"/></Storyboard></BeginStoryboard>
                </Trigger.EnterActions>
                <Trigger.ExitActions>
                  <BeginStoryboard><Storyboard><DoubleAnimation Storyboard.TargetName="Lift" Storyboard.TargetProperty="Y" To="0" Duration="0:0:0.18"/></Storyboard></BeginStoryboard>
                </Trigger.ExitActions>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="Bd" Property="Background" Value="#2E38BDF8"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <Border x:Name="Shell" CornerRadius="22" BorderThickness="1" Margin="30">
    <Border.BorderBrush>
      <LinearGradientBrush StartPoint="0,0" EndPoint="0,1">
        <GradientStop Color="#2EFFFFFF" Offset="0"/><GradientStop Color="#0DFFFFFF" Offset="0.4"/><GradientStop Color="#14FFFFFF" Offset="1"/>
      </LinearGradientBrush>
    </Border.BorderBrush>
    <Border.Background>
      <DrawingBrush Stretch="None" AlignmentX="Left" AlignmentY="Top" Viewbox="0,0,780,760" ViewboxUnits="Absolute" Viewport="0,0,780,760" ViewportUnits="Absolute">
        <DrawingBrush.Drawing>
          <DrawingGroup>
            <GeometryDrawing Geometry="M0,0 H780 V760 H0 Z">
              <GeometryDrawing.Brush>
                <LinearGradientBrush StartPoint="0,0" EndPoint="0.3,1">
                  <GradientStop Color="#FA111827" Offset="0"/><GradientStop Color="#FA0A0E15" Offset="0.55"/><GradientStop Color="#FA080B10" Offset="1"/>
                </LinearGradientBrush>
              </GeometryDrawing.Brush>
            </GeometryDrawing>
            <GeometryDrawing>
              <GeometryDrawing.Geometry><EllipseGeometry Center="130,150" RadiusX="300" RadiusY="240"/></GeometryDrawing.Geometry>
              <GeometryDrawing.Brush>
                <RadialGradientBrush><GradientStop Color="#3038BDF8" Offset="0"/><GradientStop Color="#0038BDF8" Offset="1"/></RadialGradientBrush>
              </GeometryDrawing.Brush>
            </GeometryDrawing>
            <GeometryDrawing>
              <GeometryDrawing.Geometry><EllipseGeometry Center="720,700" RadiusX="320" RadiusY="220"/></GeometryDrawing.Geometry>
              <GeometryDrawing.Brush>
                <RadialGradientBrush><GradientStop Color="#18818CF8" Offset="0"/><GradientStop Color="#00818CF8" Offset="1"/></RadialGradientBrush>
              </GeometryDrawing.Brush>
            </GeometryDrawing>
          </DrawingGroup>
        </DrawingBrush.Drawing>
      </DrawingBrush>
    </Border.Background>
    <Border.Effect><DropShadowEffect BlurRadius="40" ShadowDepth="8" Opacity="0.6" Color="#000000"/></Border.Effect>

    <StackPanel Width="760">
      <!-- блик по верхней кромке стекла -->
      <Rectangle Height="1" Margin="40,0,40,0">
        <Rectangle.Fill>
          <LinearGradientBrush StartPoint="0,0" EndPoint="1,0">
            <GradientStop Color="#00FFFFFF" Offset="0"/><GradientStop Color="#55FFFFFF" Offset="0.5"/><GradientStop Color="#00FFFFFF" Offset="1"/>
          </LinearGradientBrush>
        </Rectangle.Fill>
      </Rectangle>

      <!-- ШАПКА -->
      <Grid x:Name="SecHeader" Margin="24,14,16,6">
        <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
          <TextBlock Text="JARVIS" Foreground="#E2E8F0" FontSize="13" FontWeight="Bold" FontFamily="Segoe UI Variable Display" VerticalAlignment="Center" Margin="0,0,12,0"/>
          <Border x:Name="ChipBorder" CornerRadius="11" Padding="9,3,11,4" Background="#1438BDF8" BorderBrush="#3338BDF8" BorderThickness="1">
            <StackPanel Orientation="Horizontal">
              <Ellipse x:Name="Dot" Width="7" Height="7" Fill="#38BDF8" VerticalAlignment="Center" Margin="0,0,7,0">
                <Ellipse.Effect><DropShadowEffect x:Name="DotGlow" BlurRadius="8" ShadowDepth="0" Color="#38BDF8" Opacity="1"/></Ellipse.Effect>
              </Ellipse>
              <TextBlock x:Name="ModeChip" Text="Готов к работе" Foreground="#BAE6FD" FontSize="12" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center"/>
            </StackPanel>
          </Border>
        </StackPanel>
        <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center">
          <TextBlock x:Name="Clock" Foreground="#64748B" FontSize="12" FontFamily="Cascadia Mono" VerticalAlignment="Center" Margin="0,0,12,0"/>
          <Button x:Name="CloseBtn" Content="✕" Width="28" Height="28" Padding="0" Cursor="Hand" Foreground="#94A3B8"
                  Background="#0AFFFFFF" BorderBrush="#14FFFFFF" BorderThickness="1" FontSize="11" ToolTip="Закрыть (Esc)"/>
        </StackPanel>
      </Grid>

      <!-- ГЕРОЙ: ядро + приветствие -->
      <Grid x:Name="SecHero" Margin="24,10,24,18">
        <Grid.ColumnDefinitions><ColumnDefinition Width="168"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
        <Grid Grid.Column="0" Width="148" Height="148" HorizontalAlignment="Left">
          <Ellipse Width="148" Height="148" Stroke="#1A38BDF8" StrokeThickness="1"/>
          <Ellipse Width="132" Height="132" Stroke="#B338BDF8" StrokeThickness="2.5" StrokeDashArray="22 12" StrokeDashCap="Round" RenderTransformOrigin="0.5,0.5">
            <Ellipse.RenderTransform><RotateTransform x:Name="RotA"/></Ellipse.RenderTransform>
            <Ellipse.Effect><DropShadowEffect BlurRadius="12" ShadowDepth="0" Color="#38BDF8" Opacity="0.7"/></Ellipse.Effect>
          </Ellipse>
          <Ellipse Width="114" Height="114" Stroke="#4D38BDF8" StrokeThickness="1.2" StrokeDashArray="1 5" RenderTransformOrigin="0.5,0.5">
            <Ellipse.RenderTransform><RotateTransform x:Name="RotB"/></Ellipse.RenderTransform>
          </Ellipse>
          <Ellipse x:Name="CoreFill" Width="96" Height="96" Stroke="#3D38BDF8" StrokeThickness="1" RenderTransformOrigin="0.5,0.5">
            <Ellipse.Fill>
              <RadialGradientBrush><GradientStop Color="#3338BDF8" Offset="0"/><GradientStop Color="#1438BDF8" Offset="0.7"/><GradientStop Color="#0838BDF8" Offset="1"/></RadialGradientBrush>
            </Ellipse.Fill>
            <Ellipse.RenderTransform><ScaleTransform x:Name="CoreScale"/></Ellipse.RenderTransform>
            <Ellipse.Effect><DropShadowEffect x:Name="CoreGlow" BlurRadius="30" ShadowDepth="0" Color="#38BDF8" Opacity="0.55"/></Ellipse.Effect>
          </Ellipse>
          <StackPanel x:Name="Wave" Orientation="Horizontal" HorizontalAlignment="Center" VerticalAlignment="Center" Height="54">
            <StackPanel.Effect><DropShadowEffect BlurRadius="10" ShadowDepth="0" Color="#38BDF8" Opacity="0.8"/></StackPanel.Effect>
          </StackPanel>
        </Grid>
        <StackPanel Grid.Column="1" VerticalAlignment="Center">
          <TextBlock x:Name="Hello" Foreground="#F8FAFC" FontSize="34" FontWeight="Light" FontFamily="Segoe UI Variable Display"/>
          <TextBlock x:Name="Ask" Foreground="#94A3B8" FontSize="16" FontFamily="Segoe UI Variable Text" Margin="1,2,0,12" TextWrapping="Wrap"/>
          <Border HorizontalAlignment="Left" CornerRadius="10" Padding="10,5,12,5" Background="#0DFFFFFF" BorderBrush="#14FFFFFF" BorderThickness="1">
            <TextBlock x:Name="Weather" Foreground="#CBD5E1" FontSize="12.5" FontFamily="Segoe UI Variable Text"/>
          </Border>
          <TextBlock x:Name="Status" Text="" Foreground="#7DD3FC" FontSize="12.5" FontFamily="Segoe UI Variable Text" TextWrapping="Wrap" Margin="1,10,0,0"/>
        </StackPanel>
      </Grid>

      <!-- РАЗГОВОР: вопрос → ответ (появляется, когда задан вопрос) -->
      <Border x:Name="SecChat" Visibility="Collapsed" Margin="18,0,18,14" Padding="20,16,20,14" CornerRadius="16" BorderThickness="1"
              Background="#0D38BDF8" BorderBrush="#2638BDF8">
        <StackPanel>
          <TextBlock Text="ВЫ СПРОСИЛИ" Foreground="#64748B" FontSize="10.5" FontWeight="SemiBold" FontFamily="Segoe UI Variable Text"/>
          <TextBlock x:Name="ChatQ" Foreground="#CBD5E1" FontSize="14" FontFamily="Segoe UI Variable Text" TextWrapping="Wrap" Margin="0,4,0,12"/>
          <Grid>
            <TextBlock Text="ДЖАРВИС" Foreground="#38BDF8" FontSize="10.5" FontWeight="SemiBold" FontFamily="Segoe UI Variable Text"/>
            <TextBlock x:Name="ChatMeta" HorizontalAlignment="Right" Foreground="#475569" FontSize="10.5" FontFamily="Cascadia Mono"/>
          </Grid>
          <ScrollViewer x:Name="ChatScroll" MaxHeight="240" VerticalScrollBarVisibility="Auto" Margin="0,4,0,0">
            <TextBlock x:Name="ChatA" Foreground="#F1F5F9" FontSize="15.5" FontFamily="Segoe UI Variable Text" TextWrapping="Wrap" LineHeight="23"/>
          </ScrollViewer>
        </StackPanel>
      </Border>

      <!-- СЦЕНАРИИ -->
      <StackPanel x:Name="SecScen" Margin="24,0,24,16">
        <Grid Margin="0,0,0,10">
          <TextBlock Text="СЦЕНАРИИ" Foreground="#64748B" FontSize="10.5" FontWeight="SemiBold" FontFamily="Segoe UI Variable Text"/>
          <Button x:Name="CfgBtn" Content="⚙  Настроить" HorizontalAlignment="Right" Padding="8,2" Cursor="Hand" Foreground="#64748B"
                  Background="Transparent" BorderThickness="0" FontSize="11.5" FontFamily="Segoe UI Variable Text" Margin="0,-4,-8,0"/>
        </Grid>
        <UniformGrid x:Name="Buttons" Columns="4"/>
        <Button x:Name="Skip" Width="0" Height="0" Visibility="Collapsed"/>
      </StackPanel>

      <!-- СИСТЕМА -->
      <Border x:Name="SecSys" Margin="18,0,18,12" Padding="18,14,18,14" CornerRadius="16" BorderThickness="1">
        <Border.Background><LinearGradientBrush StartPoint="0,0" EndPoint="0,1"><GradientStop Color="#0FFFFFFF" Offset="0"/><GradientStop Color="#05FFFFFF" Offset="1"/></LinearGradientBrush></Border.Background>
        <Border.BorderBrush><LinearGradientBrush StartPoint="0,0" EndPoint="0,1"><GradientStop Color="#24FFFFFF" Offset="0"/><GradientStop Color="#0AFFFFFF" Offset="1"/></LinearGradientBrush></Border.BorderBrush>
        <StackPanel>
          <Grid Margin="0,0,0,12">
            <TextBlock Text="СИСТЕМА" Foreground="#64748B" FontSize="10.5" FontWeight="SemiBold" FontFamily="Segoe UI Variable Text"/>
            <Border HorizontalAlignment="Right" CornerRadius="8" Padding="8,1,8,2" Background="#0DFFFFFF" Margin="0,-3,0,0">
              <TextBlock x:Name="ValTemp" Text="—" Foreground="#94A3B8" FontSize="11.5" FontFamily="Cascadia Mono"/>
            </Border>
          </Grid>
          <Grid>
            <Grid.ColumnDefinitions>
              <ColumnDefinition Width="40"/><ColumnDefinition Width="*"/><ColumnDefinition Width="50"/>
              <ColumnDefinition Width="28"/>
              <ColumnDefinition Width="40"/><ColumnDefinition Width="*"/><ColumnDefinition Width="50"/>
            </Grid.ColumnDefinitions>
            <Grid.RowDefinitions><RowDefinition Height="34"/><RowDefinition Height="26"/><RowDefinition Height="38"/></Grid.RowDefinitions>
            <!-- CPU / RAM: мини-графики 60 с -->
            <TextBlock Grid.Row="0" Grid.Column="0" Text="CPU" Foreground="#94A3B8" FontFamily="Cascadia Mono" FontSize="12" VerticalAlignment="Center"/>
            <Canvas x:Name="CpuSpark" Grid.Row="0" Grid.Column="1" Height="26" ClipToBounds="True" VerticalAlignment="Center"/>
            <TextBlock x:Name="CpuVal" Grid.Row="0" Grid.Column="2" Text="—" Foreground="#F1F5F9" FontFamily="Cascadia Mono" FontSize="13" TextAlignment="Right" VerticalAlignment="Center"/>
            <TextBlock Grid.Row="0" Grid.Column="4" Text="RAM" Foreground="#94A3B8" FontFamily="Cascadia Mono" FontSize="12" VerticalAlignment="Center"/>
            <Canvas x:Name="RamSpark" Grid.Row="0" Grid.Column="5" Height="26" ClipToBounds="True" VerticalAlignment="Center"/>
            <TextBlock x:Name="RamVal" Grid.Row="0" Grid.Column="6" Text="—" Foreground="#F1F5F9" FontFamily="Cascadia Mono" FontSize="13" TextAlignment="Right" VerticalAlignment="Center"/>
            <!-- SSD / BAT: полоски -->
            <TextBlock Grid.Row="1" Grid.Column="0" Text="SSD" Foreground="#94A3B8" FontFamily="Cascadia Mono" FontSize="12" VerticalAlignment="Center"/>
            <Border x:Name="SsdTrack" Grid.Row="1" Grid.Column="1" Height="6" CornerRadius="3" Background="#14FFFFFF" VerticalAlignment="Center">
              <Border x:Name="SsdFill" HorizontalAlignment="Left" Width="0" CornerRadius="3" Background="#38BDF8"/>
            </Border>
            <TextBlock x:Name="SsdVal" Grid.Row="1" Grid.Column="2" Text="—" Foreground="#F1F5F9" FontFamily="Cascadia Mono" FontSize="13" TextAlignment="Right" VerticalAlignment="Center"/>
            <TextBlock Grid.Row="1" Grid.Column="4" Text="BAT" Foreground="#94A3B8" FontFamily="Cascadia Mono" FontSize="12" VerticalAlignment="Center"/>
            <Border x:Name="BatTrack" Grid.Row="1" Grid.Column="5" Height="6" CornerRadius="3" Background="#14FFFFFF" VerticalAlignment="Center">
              <Border x:Name="BatFill" HorizontalAlignment="Left" Width="0" CornerRadius="3" Background="#34D399"/>
            </Border>
            <TextBlock x:Name="BatVal" Grid.Row="1" Grid.Column="6" Text="—" Foreground="#F1F5F9" FontFamily="Cascadia Mono" FontSize="13" TextAlignment="Right" VerticalAlignment="Center"/>
            <!-- СЕТЬ: два графика, во всю ширину -->
            <TextBlock Grid.Row="2" Grid.Column="0" Text="NET" Foreground="#94A3B8" FontFamily="Cascadia Mono" FontSize="12" VerticalAlignment="Center"/>
            <Canvas x:Name="NetSpark" Grid.Row="2" Grid.Column="1" Grid.ColumnSpan="4" Height="28" ClipToBounds="True" VerticalAlignment="Center" Margin="0,0,12,0"/>
            <TextBlock x:Name="NetVal" Grid.Row="2" Grid.Column="5" Grid.ColumnSpan="2" Foreground="#CBD5E1" FontFamily="Cascadia Mono" FontSize="12" TextAlignment="Right" VerticalAlignment="Center"/>
          </Grid>
        </StackPanel>
      </Border>

      <!-- ИНФО -->
      <Border x:Name="SecInfo" Margin="18,0,18,12" Padding="18,11,18,11" CornerRadius="16" BorderThickness="1">
        <Border.Background><LinearGradientBrush StartPoint="0,0" EndPoint="0,1"><GradientStop Color="#0CFFFFFF" Offset="0"/><GradientStop Color="#04FFFFFF" Offset="1"/></LinearGradientBrush></Border.Background>
        <Border.BorderBrush><LinearGradientBrush StartPoint="0,0" EndPoint="0,1"><GradientStop Color="#1FFFFFFF" Offset="0"/><GradientStop Color="#0AFFFFFF" Offset="1"/></LinearGradientBrush></Border.BorderBrush>
        <Grid>
          <TextBlock x:Name="ValInfo" Foreground="#94A3B8" FontSize="11.5" FontFamily="Cascadia Mono" VerticalAlignment="Center"/>
          <TextBlock HorizontalAlignment="Right" FontSize="12" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center" MaxWidth="330" TextTrimming="CharacterEllipsis">
            <Run Text="Последнее: " Foreground="#64748B"/><Run x:Name="ValLast" Text="ожидание команд" Foreground="#E2E8F0"/>
          </TextBlock>
        </Grid>
      </Border>

      <!-- ПОДСКАЗКИ -->
      <StackPanel x:Name="SecHints" Orientation="Horizontal" Margin="26,2,24,16">
        <Border CornerRadius="5" Padding="6,1,6,2" Background="#12FFFFFF" BorderBrush="#24FFFFFF" BorderThickness="1"><TextBlock Text="Enter" Foreground="#CBD5E1" FontSize="11" FontFamily="Cascadia Mono"/></Border>
        <TextBlock Text=" выполнить предложенный    " Foreground="#64748B" FontSize="11.5" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center"/>
        <Border CornerRadius="5" Padding="6,1,6,2" Background="#12FFFFFF" BorderBrush="#24FFFFFF" BorderThickness="1"><TextBlock Text="Esc" Foreground="#CBD5E1" FontSize="11" FontFamily="Cascadia Mono"/></Border>
        <TextBlock Text=" закрыть    " Foreground="#64748B" FontSize="11.5" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center"/>
        <Border CornerRadius="5" Padding="6,1,6,2" Background="#12FFFFFF" BorderBrush="#24FFFFFF" BorderThickness="1"><TextBlock Text="«Джарвис»" Foreground="#CBD5E1" FontSize="11" FontFamily="Segoe UI Variable Text"/></Border>
        <TextBlock Text=" команда голосом" Foreground="#64748B" FontSize="11.5" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center"/>
      </StackPanel>
    </StackPanel>
  </Border>
</Window>
'@
JLog 't: before xaml'
$win = [Windows.Markup.XamlReader]::Parse($xaml)
JLog 't: xaml parsed'
$win.FindName('Hello').Text   = "$hello, сэр"
$win.FindName('Clock').Text   = $now.ToString('H:mm  ·  dddd, d MMMM', $ru)
$win.FindName('Weather').Text = $weather.Short
# как только фоновая погода пришла — обновить строку и сохранить в кэш
$wxTimer = New-Object Windows.Threading.DispatcherTimer; $wxTimer.Interval = [TimeSpan]::FromMilliseconds(500)
$wxTimer.Add_Tick({
    if (-not $wxAsync.IsCompleted) { return }
    $wxTimer.Stop()
    try {
        $r = $wxPS.EndInvoke($wxAsync) | Select-Object -Last 1
        if ($r -and $r.Short -and $r.Short -notlike '*нет интернета*') {
            $win.FindName('Weather').Text = $r.Short
            [pscustomobject]@{ Speech = $r.Speech; Short = $r.Short } | ConvertTo-Json | Set-Content $WeatherCache -Encoding UTF8
        } elseif ($win.FindName('Weather').Text -like '*загружаю*') { $win.FindName('Weather').Text = 'Погода: нет связи' }
        else { $win.FindName('Weather').Text = $win.FindName('Weather').Text.Replace('  (обновляю…)', '') }
    } catch {}
})
$wxTimer.Start()
$status = $win.FindName('Status')
$win.Add_MouseLeftButtonDown({ $win.DragMove() })

# ================= HUD: техно-минимализм v4 =================
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Net.NetworkInformation;
using System.Net.Sockets;
public static class HudSys {
    [DllImport("kernel32.dll")] static extern bool GetSystemTimes(out long idle, out long kernel, out long user);
    [StructLayout(LayoutKind.Sequential)] class MEMSTAT { public uint len = 64; public uint load; public ulong total, avail, tp, ap, tv, av, ae; }
    [DllImport("kernel32.dll")] static extern bool GlobalMemoryStatusEx([In, Out] MEMSTAT m);
    [StructLayout(LayoutKind.Sequential)] struct PWR { public byte ac, flag, pct, sys; public int life, full; }
    [DllImport("kernel32.dll")] static extern bool GetSystemPowerStatus(out PWR p);
    [DllImport("kernel32.dll")] static extern ulong GetTickCount64();
    static long pIdle, pKern, pUser; static long pNetIn, pNetOut; static DateTime pNetT;
    public static double UptimeMs() { return GetTickCount64(); }
    public static double Cpu() {
        long i, k, u; GetSystemTimes(out i, out k, out u);
        long di = i - pIdle, dt = (k - pKern) + (u - pUser);
        pIdle = i; pKern = k; pUser = u;
        return dt <= 0 ? 0 : Math.Max(0, Math.Min(100, 100.0 * (dt - di) / dt));
    }
    public static double Mem() { var m = new MEMSTAT(); GlobalMemoryStatusEx(m); return m.load; }
    public static int[] Battery() { PWR p; GetSystemPowerStatus(out p); return new int[] { p.pct, p.ac, p.flag }; }
    public static double[] Net() {
        long inn = 0, outt = 0;
        foreach (var n in NetworkInterface.GetAllNetworkInterfaces()) {
            if (n.OperationalStatus != OperationalStatus.Up || n.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
            try { var s = n.GetIPStatistics(); inn += s.BytesReceived; outt += s.BytesSent; } catch {}
        }
        var now = DateTime.UtcNow; double sec = (now - pNetT).TotalSeconds;
        double[] r = (pNetT == DateTime.MinValue || sec <= 0) ? new double[] { 0, 0 } : new double[] { (inn - pNetIn) / sec, (outt - pNetOut) / sec };
        pNetIn = inn; pNetOut = outt; pNetT = now; return r;
    }
    public static string LocalIp() {
        foreach (var n in NetworkInterface.GetAllNetworkInterfaces()) {
            if (n.OperationalStatus != OperationalStatus.Up || n.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
            var p = n.GetIPProperties(); if (p.GatewayAddresses.Count == 0) continue;
            foreach (var a in p.UnicastAddresses) if (a.Address.AddressFamily == AddressFamily.InterNetwork) return a.Address.ToString();
        }
        return "нет сети";
    }
}
// читает строки процесса в фоне, окно забирает их таймером (без зависаний интерфейса)
public class LineQueue {
    public System.Collections.Concurrent.ConcurrentQueue<string> Q = new System.Collections.Concurrent.ConcurrentQueue<string>();
    public volatile bool Closed;
    public LineQueue(System.IO.StreamReader r) {
        var t = new System.Threading.Thread(() => { try { string l; while ((l = r.ReadLine()) != null) Q.Enqueue(l); } catch {} Closed = true; });
        t.IsBackground = true; t.Start();
    }
}
'@

JLog 't: hud types compiled'
$ACCENT = '#38BDF8'; $WARN = '#FBBF24'; $VIOLET = '#818CF8'
$BC = New-Object Windows.Media.BrushConverter
function Get-Brush([string]$hex) { $BC.ConvertFromString($hex) }
$H = @{}
foreach ($n in 'CpuSpark','RamSpark','NetSpark','CpuVal','RamVal','SsdVal','BatVal','SsdFill','SsdTrack','BatFill','BatTrack','NetVal','ValTemp','ValInfo','ValLast',
               'ModeChip','ChipBorder','Dot','DotGlow','RotA','RotB','CoreScale','CoreGlow','SecHeader','SecHero','SecScen','SecSys','SecInfo','SecHints','SecChat','ChatQ','ChatA','ChatMeta','ChatScroll') { $H[$n] = $win.FindName($n) }

# ---------- звуковая волна внутри ядра ----------
$waveBars = @(); $wavePanel = $win.FindName('Wave')
for ($i = 0; $i -lt 11; $i++) {
    $r = New-Object Windows.Shapes.Rectangle; $r.Width = 3.5; $r.Height = 4; $r.RadiusX = 1.75; $r.RadiusY = 1.75
    $r.Margin = '1.7,0,1.7,0'; $r.VerticalAlignment = 'Center'; $r.Fill = Get-Brush '#7DD3FC'
    [void]$wavePanel.Children.Add($r); $waveBars += $r
}

# ---------- история и мини-графики ----------
$hist = @{ cpu = New-Object Collections.Generic.List[double]; ram = New-Object Collections.Generic.List[double]
           nin = New-Object Collections.Generic.List[double]; nout = New-Object Collections.Generic.List[double] }
function Push-Hist($list, [double]$v) { if ($list.Count -eq 0) { for ($i = 0; $i -lt 59; $i++) { $list.Add($v) } }; $list.Add($v); while ($list.Count -gt 60) { $list.RemoveAt(0) } }   # при открытии — сразу на всю ширину
function Draw-Spark($canvas, $series) {
    $canvas.Children.Clear(); $w = $canvas.ActualWidth; $h = $canvas.ActualHeight
    if ($w -le 0 -or $h -le 0) { return }
    foreach ($s in $series) {
        $list = $s[0]; $col = $s[1]; $max = [Math]::Max([double]$s[2], 1e-9)
        if ($list.Count -lt 2) { continue }
        $pts = New-Object Windows.Media.PointCollection; $n = $list.Count
        for ($i = 0; $i -lt $n; $i++) {
            $x = $w * ($i + (60 - $n)) / 59.0
            $y = $h - 1.5 - ($h - 3) * [Math]::Min(1.0, $list[$i] / $max)
            $pts.Add((New-Object Windows.Point $x, $y))
        }
        $fillPts = $pts.Clone()
        $fillPts.Add((New-Object Windows.Point $pts[$pts.Count - 1].X, $h)); $fillPts.Add((New-Object Windows.Point $pts[0].X, $h))
        $c1 = [Windows.Media.ColorConverter]::ConvertFromString($col); $c2 = $c1; $c1.A = 70; $c2.A = 0
        $gb = New-Object Windows.Media.LinearGradientBrush $c1, $c2, 90
        $pg = New-Object Windows.Shapes.Polygon; $pg.Points = $fillPts; $pg.Fill = $gb
        $pl = New-Object Windows.Shapes.Polyline; $pl.Points = $pts; $pl.Stroke = Get-Brush $col; $pl.StrokeThickness = 1.6
        $pl.StrokeLineJoin = 'Round'
        $dot = New-Object Windows.Shapes.Ellipse; $dot.Width = 5; $dot.Height = 5; $dot.Fill = Get-Brush $col
        [Windows.Controls.Canvas]::SetLeft($dot, $pts[$pts.Count - 1].X - 2.5); [Windows.Controls.Canvas]::SetTop($dot, $pts[$pts.Count - 1].Y - 2.5)
        [void]$canvas.Children.Add($pg); [void]$canvas.Children.Add($pl); [void]$canvas.Children.Add($dot)
    }
}
function Format-Rate([double]$b) { if ($b -ge 1MB) { '{0:N1}М' -f ($b / 1MB) } else { '{0:N0}К' -f ($b / 1KB) } }
$bars = @{ ssd = @{ Track = $H.SsdTrack; Fill = $H.SsdFill; Target = 0.0 }; bat = @{ Track = $H.BatTrack; Fill = $H.BatFill; Target = 0.0 } }

$script:ip = [HudSys]::LocalIp(); $script:procs = [Diagnostics.Process]::GetProcesses().Length; $script:hudTick = 0
function Update-Temp {
    try {
        $z = Get-CimInstance -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction Stop | Select-Object -First 1
        if ($z) { $c = $z.Temperature - 273.15; $H.ValTemp.Text = ('{0:N0}°C' -f $c); $H.ValTemp.Foreground = Get-Brush $(if ($c -ge 80) { $WARN } else { '#94A3B8' }) }
    } catch { $H.ValTemp.Text = '' }
}
function Update-Hud {
    try {
        $script:hudTick++
        $cpu = [HudSys]::Cpu(); $mem = [HudSys]::Mem()
        Push-Hist $hist.cpu $cpu; Push-Hist $hist.ram $mem
        $H.CpuVal.Text = ('{0,3:N0}%' -f $cpu); $H.RamVal.Text = ('{0,3:N0}%' -f $mem)
        $H.CpuVal.Foreground = Get-Brush $(if ($cpu -ge 85) { $WARN } else { '#F1F5F9' })
        $H.RamVal.Foreground = Get-Brush $(if ($mem -ge 85) { $WARN } else { '#F1F5F9' })
        Draw-Spark $H.CpuSpark @(, @($hist.cpu, $(if ($cpu -ge 85) { $WARN } else { $ACCENT }), 100))
        Draw-Spark $H.RamSpark @(, @($hist.ram, $(if ($mem -ge 85) { $WARN } else { $VIOLET }), 100))
        $d = New-Object IO.DriveInfo 'C'; $used = 1 - $d.AvailableFreeSpace / $d.TotalSize
        $bars.ssd.Target = $used; $H.SsdVal.Text = ('{0,3:N0}%' -f ($used * 100))
        $H.SsdFill.Background = Get-Brush $(if ($used -ge 0.9) { $WARN } else { $ACCENT })
        $bt = [HudSys]::Battery()
        if (($bt[2] -band 128) -or $bt[0] -eq 255) { $bars.bat.Target = 1; $H.BatVal.Text = '  AC' }
        else {
            $bars.bat.Target = $bt[0] / 100; $H.BatVal.Text = $(if ($bt[1] -eq 1) { ('{0,2}%⚡' -f $bt[0]) } else { ('{0,3}%' -f $bt[0]) })
            $H.BatFill.Background = Get-Brush $(if ($bt[0] -le 20 -and $bt[1] -ne 1) { $WARN } else { '#34D399' })
        }
        $net = [HudSys]::Net(); Push-Hist $hist.nin $net[0]; Push-Hist $hist.nout $net[1]
        $nmax = 64KB; foreach ($v in $hist.nin) { if ($v -gt $nmax) { $nmax = $v } }; foreach ($v in $hist.nout) { if ($v -gt $nmax) { $nmax = $v } }
        Draw-Spark $H.NetSpark @(@($hist.nin, $ACCENT, ($nmax * 1.1)), @($hist.nout, $WARN, ($nmax * 1.1)))
        $H.NetVal.Text = "↓$(Format-Rate $net[0])  ↑$(Format-Rate $net[1]) Б/с"
        if ($script:hudTick % 5 -eq 3) { Update-Temp;   # температура (WMI, медленно) — не в первый кадр, чтобы окно появлялось быстрее
 $script:procs = [Diagnostics.Process]::GetProcesses().Length }
        $up = [TimeSpan]::FromMilliseconds([HudSys]::UptimeMs())
        $upt = if ($up.Days) { '{0}д {1}ч {2:D2}м' -f $up.Days, $up.Hours, $up.Minutes } else { '{0}ч {1:D2}м' -f $up.Hours, $up.Minutes }
        $H.ValInfo.Text = "⏱ $upt   ◉ $($script:ip)   ≡ $($script:procs)"
    } catch { JLog ("hud err: " + $_.Exception.Message + " @ line " + $_.InvocationInfo.ScriptLineNumber) }
}

function Get-LastCommand {
    $f = Join-Path $Root 'jarvis.log'; if (-not (Test-Path $f)) { return 'ожидание команд' }
    $names = @{ work='сценарий «Работа»'; study='сценарий «Учёба»'; studio='сценарий «Студия»'; games='сценарий «Игры»'; none='отмена'; lock='блокировка'; cancel_shutdown='отмена выключения' }
    $row = Get-Content $f -Encoding UTF8 -Tail 300 | Where-Object { $_ -match "`tchoose: " -and $_ -notmatch 'test cmd|╨|╤' } | Select-Object -Last 1
    if (-not $row) { return 'ожидание команд' }
    $t, $rest = $row -split "`t", 2; $k = $rest -replace '^choose: ', ''
    $txt = if ($names.ContainsKey($k)) { $names[$k] }
           elseif ($k -like 'app:*' -or $k -like 'site:*') { 'открыть ' + (($k -split ':', 2)[1] -split '::')[0] }
           elseif ($k -like 'open:*') { 'открыть ' + $k.Substring(5) }
           elseif ($k -like 'shutdown:*') { 'выключение (запрос)' } else { $k }
    "$txt · $($t.Substring(0, 5))"
}
JLog 't: hud built'
$H.ValLast.Text = Get-LastCommand
JLog 't: last command read'
$win.FindName('CloseBtn').Add_Click({ Close-Jarvis })

$hudTimer = New-Object Windows.Threading.DispatcherTimer; $hudTimer.Interval = [TimeSpan]::FromSeconds(1)
$hudTimer.Add_Tick({ Update-Hud }); $hudTimer.Start()
$win.Add_ContentRendered({ Update-Hud })

# ---------- появление лесенкой ----------
$secs = @($H.SecHeader, $H.SecHero, $H.SecScen, $H.SecSys, $H.SecInfo, $H.SecHints)
$secShift = @()
foreach ($sec in $secs) { $sec.Opacity = 0; $tt = New-Object Windows.Media.TranslateTransform 0, 10; $sec.RenderTransform = $tt; $secShift += $tt }

# ---------- анимация ----------
$script:phase = 0.0; $script:t0 = [DateTime]::Now
$animTimer = New-Object Windows.Threading.DispatcherTimer; $animTimer.Interval = [TimeSpan]::FromMilliseconds(33)
$animTimer.Add_Tick({
    $el = ([DateTime]::Now - $script:t0).TotalSeconds
    for ($i = 0; $i -lt $secs.Count; $i++) {
        if ($secs[$i].Opacity -lt 1) {
            $k = [Math]::Max(0, [Math]::Min(1, ($el - 0.06 * $i) / 0.32)); $e = 1 - [Math]::Pow(1 - $k, 3)
            $secs[$i].Opacity = $e; $secShift[$i].Y = 10 * (1 - $e)
        }
    }
    $listening = $script:listener -and -not $script:listener.HasExited
    $confirm = $script:confirmDone -eq $false -and $script:onYes
    $state = if ($script:convState) { $script:convState }       # идёт разговор с «мозгом» — его состояние главнее
             elseif ($confirm) { 'confirm' } elseif ($script:speaking) { 'speak' } elseif ($listening) { 'listen' } else { 'idle' }
    if ($script:lastState -ne $state) {
        $script:lastState = $state
        $cfg = switch ($state) {
            'confirm' { @('Жду подтверждения', $WARN, '#FDE68A') }
            'speak'   { @('Говорю', $ACCENT, '#BAE6FD') }
            'listen'  { @('Слушаю', '#F43F5E', '#FECDD3') }
            'think'   { @('Думаю', $VIOLET, '#C7D2FE') }
            default   { @('Готов к работе', '#34D399', '#A7F3D0') }
        }
        $H.ModeChip.Text = $cfg[0]; $H.ModeChip.Foreground = Get-Brush $cfg[2]
        $H.Dot.Fill = Get-Brush $cfg[1]; $H.DotGlow.Color = [Windows.Media.ColorConverter]::ConvertFromString($cfg[1])
        $cb = [Windows.Media.ColorConverter]::ConvertFromString($cfg[1]); $cb.A = 30; $H.ChipBorder.Background = New-Object Windows.Media.SolidColorBrush $cb
        $cb.A = 80; $H.ChipBorder.BorderBrush = New-Object Windows.Media.SolidColorBrush $cb
    }
    $H.Dot.Opacity = 0.5 + 0.5 * [Math]::Abs([Math]::Sin($el * $(if ($state -eq 'idle') { 1.2 } else { 3.5 })))

    $speed = switch ($state) { 'speak' { 3.0 } 'listen' { 1.8 } 'confirm' { 2.2 } 'think' { 4.0 } default { 0.6 } }
    $script:phase += 0.033 * $speed * 4
    $H.RotA.Angle = ($H.RotA.Angle + 0.5 * $speed) % 360
    $H.RotB.Angle = ($H.RotB.Angle - 0.3 * $speed) % 360
    $amp = switch ($state) { 'speak' { 0.07 } 'listen' { 0.045 } 'confirm' { 0.05 } default { 0.02 } }
    $pulse = 1 + $amp * [Math]::Sin($script:phase * 0.8)
    $H.CoreScale.ScaleX = $pulse; $H.CoreScale.ScaleY = $pulse
    $H.CoreGlow.Opacity = 0.35 + 6 * ($pulse - 1) + $(if ($state -eq 'speak') { 0.3 } else { 0 })

    $wa = switch ($state) { 'speak' { 40 } 'listen' { 22 } 'confirm' { 26 } 'think' { 9 } default { 5 } }
    for ($i = 0; $i -lt $waveBars.Count; $i++) {
        $envl = [Math]::Sin([Math]::PI * ($i + 0.5) / $waveBars.Count)
        $v = [Math]::Abs([Math]::Sin($script:phase * 1.6 + $i * 0.62) * 0.6 + [Math]::Sin($script:phase * 2.7 + $i * 1.4) * 0.4)
        $waveBars[$i].Height = 4 + $wa * $envl * $v
        $waveBars[$i].Opacity = 0.4 + 0.6 * $envl
    }
    foreach ($bk in 'ssd', 'bat') {
        $bb = $bars[$bk]; $w = $bb.Track.ActualWidth
        if ($w -gt 0) { $bb.Fill.Width = $bb.Fill.Width + ($bb.Target * $w - $bb.Fill.Width) * 0.15 }
    }
})
$animTimer.Start()
$win.Add_Closed({ $hudTimer.Stop(); $animTimer.Stop() })
if ($env:JARVIS_SNAPSHOT) {                         # только для проверки: сохранить картинку окна
    $snapTimer = New-Object Windows.Threading.DispatcherTimer; $snapTimer.Interval = [TimeSpan]::FromSeconds($(if ($env:JARVIS_SNAPSHOT_DELAY) { [double]$env:JARVIS_SNAPSHOT_DELAY } else { 3 }))
    $snapTimer.Add_Tick({
        $snapTimer.Stop(); $el = $win.Content
        $rtb = New-Object Windows.Media.Imaging.RenderTargetBitmap ([int]$win.ActualWidth), ([int]$win.ActualHeight), 96, 96, ([Windows.Media.PixelFormats]::Pbgra32)
        $rtb.Render($el); $enc = New-Object Windows.Media.Imaging.PngBitmapEncoder
        $enc.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($rtb)); $fs = [IO.File]::Create($env:JARVIS_SNAPSHOT); $enc.Save($fs); $fs.Close()
    })
    $snapTimer.Start()
}


$script:done = $false
$script:listener = $null

function Stop-Listener {
    if ($script:listener -and -not $script:listener.HasExited) { try { $script:listener.Kill() } catch {} }
}
# приложения для команды «открой …»
$Apps = @{
    telegram  = @{ Name='Telegram';        Run={ Run $P.Telegram } }
    chrome    = @{ Name='Chrome';          Run={ Run $P.Chrome } }
    code      = @{ Name='VS Code';         Run={ Run $P.Code } }
    obsidian  = @{ Name='Obsidian';        Run={ Run $P.Obsidian } }
    miro      = @{ Name='Miro';            Run={ Run $P.Miro } }
    discord   = @{ Name='Discord';         Run={ Run $P.Discord '--processStart Discord.exe' } }
    steam     = @{ Name='Steam';           Run={ Run $P.Steam } }
    youtube   = @{ Name='YouTube';         Run={ Run $P.Chrome 'https://www.youtube.com' } }
    figma     = @{ Name='Figma';           Run={ Run $P.Chrome 'https://www.figma.com/files' } }
    explorer  = @{ Name='Проводник';       Run={ Start-Process explorer.exe } }
    downloads = @{ Name='Загрузки';        Run={ Start-Process explorer.exe (Join-Path $env:USERPROFILE 'Downloads') } }
    projects  = @{ Name='Проекты';         Run={ Start-Process explorer.exe "`"$($P.Projects)`"" } }
    documents = @{ Name='Документы';       Run={ Start-Process explorer.exe "`"$(Join-Path ([Environment]::GetFolderPath('Desktop')) 'Документы')`"" } }
    calc      = @{ Name='Калькулятор';     Run={ Start-Process calc.exe } }
    notepad   = @{ Name='Блокнот';         Run={ Start-Process notepad.exe } }
    settings  = @{ Name='Параметры';       Run={ Start-Process 'ms-settings:' } }
    packet    = @{ Name='Packet Tracer';   Run={ Run 'C:\Program Files\Cisco Packet Tracer 9.0.0\bin\PacketTracer.exe' } }
}

function Test-Clip([string]$name) { $name -and (Test-Path -LiteralPath (Join-Path $VoiceDir "$name.mp3")) }
# сказать фразу голосом Джарвиса, если она записана; иначе — короткий сигнал (без второго голоса)
function Speak-Or-Chime([string]$clip, [string]$chime = 'Asterisk') {
    if (Test-Clip $clip) { Speak $clip '' } else { [System.Media.SystemSounds]::$chime.Play() }
}

# короткое подтверждение: фраза голосом Джарвиса (или сигнал) + надпись в окне, затем окно закрывается
function Confirm-Action([string]$text, [string]$clip = '') {
    $status.Text = "✓ $text"
    $status.Foreground = $conv.ConvertFromString('#22D3EE')
    $panel.Visibility = 'Collapsed'; $win.FindName('Skip').Visibility = 'Collapsed'
    if (Test-Clip $clip) {
        Speak $clip ''
        Then { $script:closeAt = (Get-Date).AddSeconds(0.8) }   # договорил — закрыть чуть позже
        $t = New-Object Windows.Threading.DispatcherTimer; $t.Interval = [TimeSpan]::FromMilliseconds(200)
        $t.Add_Tick({ if ($script:closeAt -and (Get-Date) -ge $script:closeAt) { $this.Stop(); $win.Close() } }); $t.Start()
    } else {
        [System.Media.SystemSounds]::Asterisk.Play()
        $t = New-Object Windows.Threading.DispatcherTimer; $t.Interval = [TimeSpan]::FromSeconds(2.5)
        $t.Add_Tick({ $this.Stop(); $win.Close() }); $t.Start()
    }
}
function Format-Duration([int]$s) {
    $h = [math]::Floor($s / 3600); $m = [math]::Floor(($s % 3600) / 60)
    $parts = @(); if ($h) { $parts += "$h ч" }; if ($m) { $parts += "$m мин" }; if (-not $parts) { $parts += "$s сек" }
    $parts -join ' '
}

# Подтверждение опасной команды: вопрос в окне + сигнал, ответ голосом («подтверждаю» / «отмена»)
# или кнопкой. Нет ответа 15 секунд — отмена.
function Ask-Confirm([string]$question, [scriptblock]$onYes) {
    JLog "confirm? $question"
    $script:onYes = $onYes
    $script:confirmDone = $false
    $win.FindName('Hello').Text = 'Подтвердите, сэр'; $win.FindName('Ask').Text = ''
    $status.Text = "⚠ $question`nСкажите «подтверждаю» или «отмена»  (Esc — отмена)"
    $status.Foreground = $conv.ConvertFromString('#FBBF24')
    $win.FindName('Skip').Visibility = 'Collapsed'
    $panel.Children.Clear(); $panel.Visibility = 'Visible'
    foreach ($pair in @(@('yes', '✓  Подтверждаю'), @('no', '✕  Отмена'))) {
        $b = New-Object Windows.Controls.Button
        $b.Margin = '0,0,0,8'; $b.Padding = '14,10'; $b.Cursor = 'Hand'; $b.FontSize = 16; $b.Foreground = 'White'
        $b.Background = $conv.ConvertFromString($(if ($pair[0] -eq 'yes') { '#33F43F5E' } else { '#1A22D3EE' }))
        $b.BorderBrush = $conv.ConvertFromString('#3322D3EE'); $b.BorderThickness = 1
        $b.Content = $pair[1]; $b.Tag = $pair[0]
        $b.Add_Click({ param($s, $e) Resolve-Confirm $s.Tag })
        [void]$panel.Children.Add($b)
    }
    Speak-Or-Chime 'confirm' 'Exclamation'
    # слушаем ответ
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = 'python'; $psi.Arguments = "`"$ListenScript`" 15 --confirm"
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [Text.Encoding]::UTF8; $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    try { $script:listener = [Diagnostics.Process]::Start($psi) } catch { $script:listener = $null }
    # (цвет точки — по состоянию)
    $script:cpoll = New-Object Windows.Threading.DispatcherTimer
    $script:cpoll.Interval = [TimeSpan]::FromMilliseconds(300)
    $script:cpoll.Add_Tick({
        if ($script:confirmDone) { $script:cpoll.Stop(); return }
        if ($script:listener -and -not $script:listener.HasExited) { return }
        $script:cpoll.Stop()
        $ans = if ($script:listener) { ($script:listener.StandardOutput.ReadToEnd()).Trim() } else { '' }
        Resolve-Confirm $ans
    })
    $script:cpoll.Start()
}
function Resolve-Confirm([string]$ans) {
    if ($script:confirmDone) { return }
    $script:confirmDone = $true
    Stop-Listener
    # (цвет точки — по состоянию)
    $win.FindName('Hello').Text = 'Готово, сэр'
    JLog "confirm answer: [$ans]"
    if ($ans -eq 'yes') { & $script:onYes }
    elseif ($ans -eq 'no') { Confirm-Action 'Отменено, сэр' 'cancelled' }
    else { Confirm-Action 'Не услышал подтверждения — отменено' 'no_confirm' }
}

function Choose([string]$key) {
    if ($script:done) { return }
    $script:done = $true
    Stop-Listener
    JLog "choose: $key"
    if ($key -ne 'talk' -and $key -ne 'ask' -and $key -ne 'listen') { Stop-Brain }   # разговора не будет — освободить память

    # --- команды, которые подтверждаются в окне ---
    if ($key -eq 'pwcheck') {                          # проверка пароля на утечки — отдельное окно
        Start-Process explorer.exe "`"$(Join-Path $Root 'Проверка пароля.lnk')`""
        Confirm-Action 'Открываю проверку пароля' 'opening'; return
    }
    if ($key -eq 'talk' -or $key -eq 'ask' -or $key -eq 'listen') {   # разговор с Claude: дальше говорит «мозг»
        # основной Python 3.12 напрямую, а не «переходник» из .venv-brain (он падает с кодом 103)
        $py = $script:BrainPython
        if (-not $py) { JLog "brain python not found"; Set-ConvStatus '⚠ Не найден Python 3.12 для разговора' '#FBBF24'; return }
        # ask: сразу ответить на только что заданный вопрос; listen: «Слушаю, сэр» уже прозвучало — сразу слушать
        $extra = if ($key -eq 'ask') { ' --ask' } elseif ($key -eq 'listen') { ' --listen' } else { '' }
        Stop-Listener; $script:done = $true
        Start-Conversation $py $extra; return
    }
    if ($key -eq 'lock') {
        Confirm-Action 'Блокирую компьютер' 'lock'
        Start-Process rundll32.exe 'user32.dll,LockWorkStation'; return
    }
    if ($key -like 'shutdown:*') {
        $secs = [int]($key.Split(':')[1]); if ($secs -lt 30) { $secs = 30 }
        $at = (Get-Date).AddSeconds($secs).ToString('H:mm')
        # опасная команда — только после подтверждения голосом или кнопкой
        $script:pendingSecs = $secs; $script:pendingAt = $at
        Ask-Confirm "Выключить компьютер через $(Format-Duration $secs), в ${at}?" {
            & shutdown.exe /a 2>$null | Out-Null      # заменить прошлый таймер, если был
            & shutdown.exe /s /t $script:pendingSecs | Out-Null
            JLog "shutdown set: $($script:pendingSecs)s"
            Confirm-Action "Выключу компьютер в $($script:pendingAt). Отмена: «Джарвис» → «отмени выключение»" 'shutdown_set'
        }
        return
    }
    if ($key -eq 'cancel_shutdown') {
        & shutdown.exe /a 2>$null | Out-Null
        Confirm-Action 'Выключение отменено' 'shutdown_cancel'; return
    }
    if ($key -like 'open:*') {
        $a = $Apps[$key.Split(':')[1]]
        if ($a) { & $a.Run; Confirm-Action "Открываю $($a.Name)" 'opening'; return }
    }
    if ($key -like 'site:*') {                         # сайт в браузере по умолчанию
        $name, $url = $key.Substring(5) -split '::', 2
        Start-Process explorer.exe "`"$url`""
        Confirm-Action "Открываю $name" 'opening'; return
    }
    if ($key -like 'app:*') {                          # любая программа из меню «Пуск»
        $name, $id = $key.Substring(4) -split '::', 2
        Start-Process explorer.exe "shell:AppsFolder\$id"
        Confirm-Action "Открываю $name" 'opening'; return
    }

    # --- режимы ---
    $panel.Visibility = 'Collapsed'; $win.FindName('Skip').Visibility = 'Collapsed'
    $status.Foreground = $conv.ConvertFromString('#22D3EE')
    if ($key -and $modes.Contains($key)) {
        $m = $modes[$key]
        $status.Text = "✓ $($m.Title): запускаю…   (Esc — закрыть)"
        & $m.Do
        Speak $key $m.Say
    } else {
        $status.Text = '✓ Как скажете, сэр'
        Speak 'none' 'Как скажете, сэр. Я рядом, если понадоблюсь.'
    }
    Then { $win.Close() }
}

# ---------- разговор прямо в окне: вопрос → обработка → ответ ----------
# «мозг» (jarvis_brain.py --embedded) слушает, спрашивает Claude и говорит сам,
# а окну присылает шаги JSON-строками: слушаю / распознаю / думаю / ответ / говорю / конец
$script:brain = $null; $script:brainQ = $null; $script:convState = $null
function Stop-Brain {
    if ($script:brain -and -not $script:brain.HasExited) { try { $script:brain.Kill() } catch {} }
}
function Start-BrainProcess([string]$py, [string]$brainArgs) {
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $py; $psi.Arguments = "-u `"$(Join-Path $Root 'jarvis_brain.py')`" $brainArgs"
    $psi.WorkingDirectory = $Root; $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.StandardOutputEncoding = [Text.Encoding]::UTF8
    $psi.RedirectStandardInput = $true
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $script:brain = $null
    try { $script:brain = [Diagnostics.Process]::Start($psi) } catch { JLog ("brain ERR " + $_.Exception.Message) }
    if ($script:brain) { $script:brainQ = New-Object LineQueue $script:brain.StandardOutput }
}
# заранее загрузить «мозг» (Whisper + голос ~8 с), пока вы говорите — ответ начнётся без этой паузы
function Start-BrainStandby {
    if (-not $script:BrainPython -or ($script:brain -and -not $script:brain.HasExited)) { return }
    Start-BrainProcess $script:BrainPython '--embedded --standby'
    if ($script:brain) { JLog ("brain standby pid " + $script:brain.Id) }
}
function Set-ConvStatus([string]$text, [string]$color = '#7DD3FC') { $status.Text = $text; $status.Foreground = $conv.ConvertFromString($color) }
function Start-Conversation([string]$py, [string]$extra) {
    # окно остаётся: прячем сценарии, показываем блок разговора
    $H.SecScen.Visibility = 'Collapsed'; $H.SecHints.Visibility = 'Collapsed'; $H.SecInfo.Visibility = 'Collapsed'
    $win.FindName('Hello').Text = 'Секунду, сэр'
    $win.FindName('Ask').Text = 'Режим разговора · Esc — закончить'
    Set-ConvStatus '⏳ Подключаю слух и голос…'
    $script:convState = 'think'
    if ($extra -eq ' --ask') { $H.SecChat.Visibility = 'Visible'; $H.ChatQ.Text = '…распознаю ваш вопрос'; $H.ChatA.Text = '' }
    if ($extra -eq ' --listen') { Set-ConvStatus '🎙 Слушаю… команда или любой вопрос' }
    if ($script:brain -and -not $script:brain.HasExited) {
        # «мозг» уже загружен заранее (режим ожидания) — просто говорим ему, что делать
        $bcmd = if ($extra -eq ' --ask') { 'ask' } elseif ($extra -eq ' --listen') { 'listen' } else { 'talk' }
        try { $script:brain.StandardInput.WriteLine($bcmd); $script:brain.StandardInput.Flush() } catch { JLog ("brain stdin ERR " + $_.Exception.Message) }
        JLog ("talk: standby brain pid " + $script:brain.Id + $extra)
    } else {
        Start-BrainProcess $py "--embedded$extra"
        if (-not $script:brain) { Set-ConvStatus '⚠ Не удалось запустить разговор' '#FBBF24'; $script:convState = $null; return }
        JLog ("talk: brain embedded pid " + $script:brain.Id + $extra)
    }
    $script:thinkT0 = $null
    $script:bpoll = New-Object Windows.Threading.DispatcherTimer
    $script:bpoll.Interval = [TimeSpan]::FromMilliseconds(120)
    $script:bpoll.Add_Tick({
        $line = $null
        while ($script:brainQ.Q.TryDequeue([ref]$line)) { Handle-BrainEvent $line }
        if ($script:convState -eq 'think' -and $script:thinkT0) {          # живой счётчик, пока Claude думает
            $H.ChatMeta.Text = "$($script:thinkModel) · {0:0} с" -f ((Get-Date) - $script:thinkT0).TotalSeconds
        }
        if ($script:brainQ.Closed -and $script:brainQ.Q.IsEmpty -and $script:brain.HasExited) {
            $script:bpoll.Stop()
            JLog ("brain exit " + $script:brain.ExitCode)
            if ($script:convState -ne 'end') { Set-ConvStatus '⚠ Разговор прервался (подробности — jarvis_brain.log)' '#FBBF24' }
            $script:convState = $null
            $t = New-Object Windows.Threading.DispatcherTimer; $t.Interval = [TimeSpan]::FromSeconds(2.5)
            $t.Add_Tick({ $this.Stop(); $win.Close() }); $t.Start()
        }
    })
    $script:bpoll.Start()
}
function Handle-BrainEvent([string]$line) {
    try { $ev = $line | ConvertFrom-Json } catch { return }
    if ($ev.heard) {
        $H.SecChat.Visibility = 'Visible'
        $H.ChatQ.Text = "«$($ev.heard)»"; $H.ChatA.Text = ''; $H.ChatMeta.Text = ''
        return
    }
    if ($ev.answer) {
        $H.SecChat.Visibility = 'Visible'
        $H.ChatA.Text = $ev.answer; $H.ChatScroll.ScrollToTop()
        if ($ev.model) { $H.ChatMeta.Text = "$($ev.model) · $($ev.seconds) с" }
        $win.FindName('Hello').Text = 'Готово, сэр'
        return
    }
    if ($ev.action) { Set-ConvStatus "⚡ Выполняю: $($ev.action)" '#22D3EE'; return }
    if ($ev.do) {                                       # команда из разговора: завершаем разговор и выполняем её окном
        JLog "brain asks: $($ev.do)"
        $script:bpoll.Stop(); Stop-Brain; $script:convState = $null
        if ([string]$ev.do -like 'shutdown:*') { $H.SecScen.Visibility = 'Visible' }   # там кнопки подтверждения
        $script:done = $false; Choose ([string]$ev.do); return
    }
    switch ($ev.state) {
        'loading'   { Set-ConvStatus '⏳ Подключаю слух и голос…'; $script:convState = 'think' }
        'listen'    { $win.FindName('Hello').Text = 'Слушаю, сэр'
                      Set-ConvStatus '🎙 Говорите — задайте вопрос (тишина 30 с — закончу)' '#FDA4AF'; $script:convState = 'listen' }
        'recognize' { Set-ConvStatus '✍ Распознаю речь…'; $script:convState = 'think' }
        'think'     { $win.FindName('Hello').Text = 'Думаю, сэр'
                      $names = @{ haiku = 'Haiku · быстро'; sonnet = 'Sonnet'; opus = 'Opus · глубоко' }
                      $script:thinkModel = $ev.model; $script:thinkT0 = Get-Date
                      Set-ConvStatus "🧠 Обрабатываю вопрос — $($names[[string]$ev.model])…" '#C7D2FE'
                      $H.ChatA.Text = '…'; $script:convState = 'think' }
        'speak'     { $script:thinkT0 = $null
                      Set-ConvStatus '🔊 Отвечаю голосом… потом можно спросить ещё' '#BAE6FD'; $script:convState = 'speak' }
        'end'       { $script:convState = 'end'; $win.FindName('Hello').Text = 'Я рядом, сэр'
                      Set-ConvStatus '✓ Разговор окончен. Зовите: «Джарвис»' '#34D399' }
    }
}

# закрыть сразу: оборвать речь, перестать слушать, убрать окно
function Close-Jarvis {
    $script:done = $true
    Stop-Speech
    Stop-Listener
    Stop-Brain
    $win.Close()
}

$conv  = New-Object Windows.Media.BrushConverter
$panel = $win.FindName('Buttons')
# сценарий, который Джарвис предлагает (Enter): днём — работа, вечером — игры
$script:suggest = if ($now.Hour -ge 6 -and $now.Hour -lt 18) { 'work' } else { 'games' }
$short = @{ work = 'Работа'; study = 'Учёба'; studio = 'Студия'; games = 'Игры' }
$glyph = @{ work = [char]0xE943; study = [char]0xE7BE; studio = [char]0xE714; games = [char]0xE7FC }
$iconFont = if ([Windows.Media.Fonts]::SystemFontFamilies.Source -contains 'Segoe Fluent Icons') { 'Segoe Fluent Icons' } else { 'Segoe MDL2 Assets' }
$win.FindName('Hello').Text = $hello
$win.FindName('Ask').Text = "Запустить сценарий «$($short[$script:suggest])»?"

foreach ($key in $modes.Keys) {
    $m = $modes[$key]; $isS = ($key -eq $script:suggest)
    $b = New-Object Windows.Controls.Button
    $b.Margin = '0,0,10,0'; $b.Padding = '14,12,12,12'; $b.Cursor = 'Hand'; $b.BorderThickness = 1
    $b.HorizontalContentAlignment = 'Stretch'
    $b.Background = $conv.ConvertFromString($(if ($isS) { '#1F38BDF8' } else { '#0AFFFFFF' }))
    $b.BorderBrush = $conv.ConvertFromString($(if ($isS) { '#6638BDF8' } else { '#17FFFFFF' }))
    $sp = New-Object Windows.Controls.StackPanel
    $top = New-Object Windows.Controls.Grid
    $ic = New-Object Windows.Controls.TextBlock; $ic.Text = $glyph[$key]; $ic.FontFamily = $iconFont; $ic.FontSize = 18
    $ic.Foreground = $conv.ConvertFromString($(if ($isS) { '#7DD3FC' } else { '#94A3B8' }))
    [void]$top.Children.Add($ic)
    if ($isS) {
        $tag = New-Object Windows.Controls.Border; $tag.CornerRadius = 5; $tag.Padding = '5,0,5,1'; $tag.HorizontalAlignment = 'Right'; $tag.VerticalAlignment = 'Top'
        $tag.Background = $conv.ConvertFromString('#2638BDF8'); $tag.BorderBrush = $conv.ConvertFromString('#5538BDF8'); $tag.BorderThickness = 1
        $tt = New-Object Windows.Controls.TextBlock; $tt.Text = 'Enter'; $tt.FontFamily = 'Cascadia Mono'; $tt.FontSize = 10; $tt.Foreground = $conv.ConvertFromString('#BAE6FD')
        $tag.Child = $tt; [void]$top.Children.Add($tag)
    }
    $t1 = New-Object Windows.Controls.TextBlock; $t1.Text = $short[$key]; $t1.FontSize = 15; $t1.FontWeight = 'SemiBold'; $t1.Margin = '0,10,0,2'
    $t1.FontFamily = 'Segoe UI Variable Display'; $t1.Foreground = $conv.ConvertFromString('#F1F5F9')
    $t2 = New-Object Windows.Controls.TextBlock; $t2.Text = $m.Sub; $t2.FontSize = 11; $t2.TextTrimming = 'CharacterEllipsis'
    $t2.FontFamily = 'Segoe UI Variable Text'; $t2.Foreground = $conv.ConvertFromString('#64748B')
    [void]$sp.Children.Add($top); [void]$sp.Children.Add($t1); [void]$sp.Children.Add($t2); $b.Content = $sp
    $b.Tag = $key; $b.ToolTip = $m.Sub
    $b.Add_Click({ param($s, $e) Choose $s.Tag })
    [void]$panel.Children.Add($b)
}
$win.FindName('CfgBtn').ToolTip = 'Открыть папку Джарвиса (сценарии, фразы, журнал)'
$win.FindName('CfgBtn').Add_Click({ Start-Process explorer.exe "`"$Root`"" })
$win.FindName('Skip').Add_Click({ Choose 'none' })
$win.Add_KeyDown({
    param($s, $e)
    if ($e.Key -eq 'Escape') { Close-Jarvis }
    elseif ($e.Key -eq 'Return') {
        if ($script:confirmDone -eq $false -and $script:onYes) { Resolve-Confirm 'yes' }   # в подтверждении Enter = «подтверждаю»
        elseif (-not $script:done) { Choose $script:suggest }
    }
})

function Show-Menu([string]$text) {
    $status.Text = $text
    $panel.Visibility = 'Visible'
    $win.FindName('Skip').Visibility = 'Visible'
    # закрыть само через 3 минуты после появления меню
    $script:timer = New-Object Windows.Threading.DispatcherTimer
    $script:timer.Interval = [TimeSpan]::FromMinutes(3)
    $script:timer.Add_Tick({ $script:timer.Stop(); if (-not $script:done) { $script:done = $true; Stop-Listener; $win.Close() } })
    $script:timer.Start()
}

# ---------- слушаем микрофон в фоне ----------
# сигнал «можно слушать»: распознавание грузится заранее и включает микрофон, когда Джарвис договорил
$listenGo = New-Object Threading.EventWaitHandle($false, [Threading.EventResetMode]::ManualReset, 'Local\JarvisListenGo')
[void]$listenGo.Reset()
function Start-Listening([switch]$Gated) {
    JLog ('Start-Listening' + $(if ($Gated) { ' (gated)' } else { '' }))
    if (-not (Test-Path -LiteralPath $ListenScript)) { Show-Menu 'Выберите кнопкой'; return }
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = 'python'; $psi.Arguments = "`"$ListenScript`" $ListenSeconds" + $(if ($Gated) { ' --wait-go' } else { '' })
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [Text.Encoding]::UTF8; $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    try { $script:listener = [Diagnostics.Process]::Start($psi); JLog ("listener pid " + $script:listener.Id) } catch { JLog ("listener ERR " + $_.Exception.Message) }
    if (-not $script:listener) { Show-Menu 'Выберите кнопкой'; return }
    $status.Text = "🎙 Слушаю… команда или любой вопрос — отвечу"
    # (цвет точки — по состоянию)
    $script:poll = New-Object Windows.Threading.DispatcherTimer
    $script:poll.Interval = [TimeSpan]::FromMilliseconds(300)
    $script:poll.Add_Tick({
        if ($script:done) { $script:poll.Stop(); return }
        if (-not $script:listener.HasExited) { return }
        $script:poll.Stop()
        # (цвет точки — по состоянию)
        $heard = ($script:listener.StandardOutput.ReadToEnd()).Trim()
        $errTxt = $script:listener.StandardError.ReadToEnd()
        JLog ("listener exit=" + $script:listener.ExitCode + " heard=[" + $heard + "] err=[" + $errTxt + "]")
        if ($heard) { Choose $heard }
        else {
            Show-Menu 'Не расслышал — выберите кнопкой'
            Speak 'repeat' 'Простите, сэр, не расслышал. Можно выбрать кнопкой.'
        }
    })
    $script:poll.Start()
}

# ---------- сценарий: окно показалось → говорим → слушаем ----------
$win.Add_ContentRendered({
    $win.Activate() | Out-Null                       # чтобы Esc срабатывал сразу
    JLog 't: window shown'
    if ($env:JARVIS_TEST_CMD) {                       # только для проверки: сразу выполнить команду
        JLog "test cmd: $env:JARVIS_TEST_CMD"
        if ($env:JARVIS_TEST_STANDBY) {               # проверка с заранее загруженным «мозгом»: команда через N секунд
            Start-BrainStandby
            $script:testT = New-Object Windows.Threading.DispatcherTimer; $script:testT.Interval = [TimeSpan]::FromSeconds([double]$env:JARVIS_TEST_STANDBY)
            $script:testT.Add_Tick({ $script:testT.Stop(); Choose $env:JARVIS_TEST_CMD }); $script:testT.Start(); return
        }
        Choose $env:JARVIS_TEST_CMD; return
    }
    if ($Quick) {
        # быстрый вызов (слово «Джарвис» или Ctrl+Alt+J): без приветствия — сигнал и сразу слушаем
        JLog 'quick'
        $win.FindName('Hello').Text = 'Слушаю, сэр'
        if ($script:BrainPython -and $env:JARVIS_LISTEN -ne 'vosk') {
            # команды и вопросы слушает Whisper («мозг»): он понимает речь намного лучше Vosk
            Start-BrainStandby
            Speak-Or-Chime 'listening'
            Then { JLog 't: whisper listen'; Choose 'listen' }
            return
        }
        Start-Listening -Gated                       # распознавание грузится, пока звучит «Слушаю, сэр»
        Speak-Or-Chime 'listening'                    # «Слушаю, сэр» голосом Джарвиса или сигнал
        Then { [void]$listenGo.Set(); JLog 't: mic on' }
        Start-BrainStandby                            # и «мозг» заранее — на случай вопроса
        return
    }
    JLog 'speaking'
    Start-Listening -Gated
    Speak $part "$hello, сэр."
    Speak 'systems' 'Все системы работают в штатном режиме.'
    if ($SpeakDetails) { Say $timeText; Say $weather.Speech }   # время и погода — голосом Павел (выключено: один голос)
    Speak 'ask' 'Чем займёмся сегодня? Работа, учёба, студия или игры?'
    Then { JLog ('spoken, done=' + $script:done); [void]$listenGo.Set() }
    Start-BrainStandby
})

# главный «пульс»: двигает очередь речи и ловит повторный Ctrl+Alt+J
$pulse = New-Object Windows.Threading.DispatcherTimer
$pulse.Interval = [TimeSpan]::FromMilliseconds(100)
$pulse.Add_Tick({
    if ($closeEvt.WaitOne(0)) { JLog 'closed by hotkey'; Close-Jarvis; return }
    Step-Speech
})
$pulse.Start()
$win.Add_Closed({ $pulse.Stop(); Stop-Speech; Stop-Brain })

# повторный Ctrl+Alt+J: Windows не запускает ярлык заново, а шлёт окну SC_HOTKEY/активацию — ловим и закрываемся
$win.Add_SourceInitialized({
    $src = [Windows.Interop.HwndSource]::FromHwnd((New-Object Windows.Interop.WindowInteropHelper $win).Handle)
    $src.AddHook([Windows.Interop.HwndSourceHook]{
        param($hwnd, $msg, $wParam, $lParam, [ref]$handled)
        if ($msg -eq 0x0112 -and (($wParam.ToInt64() -band 0xFFF0) -eq 0xF150)) {   # WM_SYSCOMMAND / SC_HOTKEY
            JLog 'closed by hotkey (SC_HOTKEY)'; Close-Jarvis; $handled.Value = $true
        }
        [IntPtr]::Zero
    })
})


JLog 't: showdialog'
[void]$win.ShowDialog()
Stop-Listener