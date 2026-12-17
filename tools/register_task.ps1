<#
  FAX定期送信をタスクスケジューラに登録する（毎週 火・金 17:00、スリープから起こして実行）

  使い方（PowerShell。管理者でなくても可）:
    リハーサル運転（一斉2を選ぶところまで行い「送信中止」＝送信しない）で登録:
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -Mode Rehearsal
    本番（一斉2へ実際に送信）で登録:
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -Mode Production
    登録内容の確認 / 今すぐ1回動かす / 削除:
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -Show
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -RunNow
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -Remove
    定期実行を一時的に止める / 再開する（登録内容はそのまま）:
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -Off
      powershell -ExecutionPolicy Bypass -File tools\register_task.ps1 -On

  曜日・時刻を変える例: -Days Tuesday,Friday -At 17:00
  実行は「ユーザーがログオンしている時」だけ（FAXドライバーの送信画面を操作するため）。
  スリープから起こすには「スリープ解除タイマーの許可（電源に接続）＝有効」が必要（README 参照）。
#>
param(
    [ValidateSet('Production', 'Rehearsal')]
    [string]$Mode,
    [string[]]$Days = @('Tuesday', 'Friday'),
    [string]$At = '17:00',
    [string]$Settings = 'config\settings.production.toml',
    [switch]$Show,
    [switch]$RunNow,
    [switch]$Remove,
    [switch]$Off,
    [switch]$On
)

$ErrorActionPreference = 'Stop'
$TaskName = 'FAX定期送信'
$TaskPath = '\FAX\'
$Repo = Split-Path -Parent $PSScriptRoot

function Show-Task {
    $t = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
    if (-not $t) { Write-Host '登録されていません。'; return }
    $i = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $TaskPath
    Write-Host ('タスク     : ' + $TaskPath + $TaskName)
    Write-Host ('オン/オフ  : ' + $(if ($t.State -eq 'Disabled') { 'オフ（定期実行しない）' } else { 'オン（定期実行する）' }))
    Write-Host ('実行内容   : ' + $t.Actions[0].Execute + ' ' + $t.Actions[0].Arguments)
    Write-Host ('画面表示   : ' + $(if ($t.Actions[0].Execute -match 'pyw\.exe$') { '出さない（pyw.exe）' } else { '黒い画面が出る（py.exe）→ -Mode で登録し直すと非表示になります' }))
    Write-Host ('作業フォルダ: ' + $t.Actions[0].WorkingDirectory)
    # DaysOfWeek は曜日の合計値（日=1 月=2 火=4 水=8 木=16 金=32 土=64）なので曜日名に直して表示する
    $names = @(@(1, '日'), @(2, '月'), @(4, '火'), @(8, '水'), @(16, '木'), @(32, '金'), @(64, '土'))
    foreach ($tr in $t.Triggers) {
        $mask = [int]$tr.DaysOfWeek
        $days = ($names | Where-Object { $mask -band $_[0] } | ForEach-Object { $_[1] }) -join '・'
        Write-Host ('予定       : 毎週 ' + $days + '曜 ' + ([datetime]$tr.StartBoundary).ToString('HH:mm'))
    }
    $isRehearsal = $t.Actions[0].Arguments -match '--rehearsal'
    Write-Host ('区分       : ' + $(if ($isRehearsal) { 'リハーサル（送信しない）' } else { '本番送信' }))
    Write-Host ('スリープから起こす: ' + $t.Settings.WakeToRun)
    Write-Host ('次回実行   : ' + $i.NextRunTime)
    if ($i.LastTaskResult -eq 267011) {
        Write-Host '前回実行   : まだ一度も実行していません'
    } else {
        Write-Host ('前回実行   : ' + $i.LastRunTime + '（結果コード ' + $i.LastTaskResult + '、0=正常）')
    }
}

if ($Show) { Show-Task; exit 0 }

if ($Off -or $On) {
    if (-not (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue)) {
        Write-Host '登録されていません。先に -Mode Production で登録してください。' -ForegroundColor Yellow
        exit 2
    }
    if ($Off) {
        Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
        Write-Host '定期実行をオフにしました（登録内容は残っています。-On で再開）。' -ForegroundColor Green
    } else {
        Enable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath | Out-Null
        Write-Host '定期実行をオンにしました。' -ForegroundColor Green
    }
    Show-Task
    exit 0
}

if ($Remove) {
    if (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Confirm:$false
        Write-Host '定期送信のタスクを削除しました。' -ForegroundColor Green
    } else { Write-Host '登録されていません。' }
    exit 0
}

if ($RunNow) {
    Start-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
    Write-Host '今すぐ1回実行しました。結果は C:\FAX\ログ の run_日時.log を確認してください。' -ForegroundColor Green
    exit 0
}

if (-not $Mode) {
    Write-Host '-Mode Rehearsal（送信しない）か -Mode Production（本番送信）を指定してください。' -ForegroundColor Yellow
    exit 2
}

# 画面（コンソール）を出さずに動かすため pyw.exe を使う（無ければ py.exe）。結果は C:\FAX\ログ と結果CSVで確認する
$py = (Get-Command pyw -ErrorAction SilentlyContinue).Source
if (-not $py) {
    $py = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($py) { Write-Host '⚠ pyw.exe が見つからないため py.exe で登録します（実行中は黒い画面が出ます）。' -ForegroundColor Yellow }
}
if (-not $py) { throw 'Python ランチャー（pyw / py）が見つかりません' }
if (-not (Test-Path -LiteralPath (Join-Path $Repo $Settings))) { throw ('設定ファイルがありません: ' + (Join-Path $Repo $Settings)) }

# スリープ解除タイマーの設定を確認（変更はしない）
$out = (powercfg /q SCHEME_CURRENT SUB_SLEEP RTCWAKE 2>&1 | Out-String)
$vals = [regex]::Matches($out, '0x[0-9a-fA-F]{8}') | ForEach-Object { [Convert]::ToInt32($_.Value, 16) }
if ($vals.Count -ge 2 -and $vals[$vals.Count - 2] -eq 0) {
    Write-Host '⚠ スリープ解除タイマーの許可（電源に接続）が「無効」です。スリープ中は起きずに送信されません（README の手順で有効に）。' -ForegroundColor Yellow
}

$arg = '-m faxjob run --settings "' + $Settings + '"'
if ($Mode -eq 'Rehearsal') { $arg += ' --rehearsal' }
$action = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory $Repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Days -At $At
# スリープから起こす／バッテリーでも実行／予定時刻を逃したら後から実行しない（遅れて社外へ送らないため）
$settingsObj = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId ($env:USERDOMAIN + '\' + $env:USERNAME) -LogonType Interactive -RunLevel Limited
$desc = 'FAX定期送信（' + $Mode + '）：config\master.csv に一致するファイルを1回のFAXにまとめて送る。'
Register-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Action $action -Trigger $trigger `
    -Settings $settingsObj -Principal $principal -Description $desc -Force | Out-Null

if ($Mode -eq 'Production') {
    Write-Host '本番送信（一斉2へ実際に送信）で登録しました。' -ForegroundColor Green
} else {
    Write-Host 'リハーサル運転（送信中止で終える＝送信しない）で登録しました。' -ForegroundColor Green
}
Show-Task
