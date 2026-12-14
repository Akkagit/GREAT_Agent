param([ValidateSet('outage','recovery','test')][string]$Kind,
      [ValidateSet('api','research-worker','research-tunnel','supervisor')][string]$Role)
$ErrorActionPreference = 'Stop'
$appId = 'GREATAgent.ServiceSupervisor'
# A dedicated per-user sender; no machine-wide policy or notification setting is changed.
$appKey = 'HKCU:\Software\Classes\AppUserModelId\' + $appId
$null = New-Item -Path $appKey -Force
$null = New-ItemProperty -Path $appKey -Name DisplayName -Value 'GREAT Agent' -PropertyType String -Force
$null = New-ItemProperty -Path $appKey -Name ShowInSettings -Value 1 -PropertyType DWord -Force
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$labels = @{api='网页 API'; 'research-worker'='科研 Worker'; 'research-tunnel'='公网隧道'; supervisor='服务守护'}
$titles = @{outage='GREAT Agent：服务需要检查'; recovery='GREAT Agent：服务已恢复'; test='GREAT Agent：桌面通知测试'}
$details = @{outage='已超过 60 秒未就绪。点击查看自动恢复进度或需要处理的原因。';
             recovery='已恢复可用。点击查看本机服务状态。'; test='已启用。发生持续故障和恢复时，将在这里提醒。'}
$title = [Security.SecurityElement]::Escape($titles[$Kind])
$message = [Security.SecurityElement]::Escape($labels[$Role] + $details[$Kind])
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast activationType="protocol" launch="http://127.0.0.1:8767/"><visual><binding template="ToastGeneric"><text>' + $title + '</text><text>' + $message + '</text></binding></visual></toast>')
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$toast.Tag = $Role
$toast.Group = 'GREATServices'
$toast.ExpirationTime = [DateTimeOffset]::Now.AddHours(4)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)
# Windows PowerShell's WinRT projection can expose enum value 0 (Enabled) as
# null after the notification service refreshes. Nonzero disabled values remain explicit.
if ($null -ne $notifier.Setting -and $notifier.Setting.ToString() -ne 'Enabled') { throw ('Windows notifications are disabled: ' + $notifier.Setting) }
$notifier.Show($toast)
Write-Output 'Notification submitted.'
