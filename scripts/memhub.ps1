<#
  memhub.ps1 - Memory Hub 命令行封装（Windows PowerShell 5.1+ / PowerShell 7）

  这是唯一实现，放在项目仓库里随代码版本走：
    <repo>\scripts\memhub.ps1

  密钥顺序：
    1. 环境变量 MEMORY_HUB_KEY
    2. %USERPROFILE%\.memory-hub\api-key.txt 首行
    3. <repo>\data\API_KEY.txt（本机部署时的服务端密钥）

  示例：
    .\memhub.ps1 search -Query "爬虫 限速" -TopK 5
    .\memhub.ps1 get -Id 4
    .\memhub.ps1 save -Title "标题" -Category 技术 -Tags "a,b" -ContentFile C:\Temp\n.md
    .\memhub.ps1 update -Id 4 -ContentFile C:\Temp\n.md
    .\memhub.ps1 delete -Id 4 -Force
#>
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [ValidateSet('list', 'get', 'search', 'save', 'update', 'delete')]
  [string]$Action,

  [int]$Id = 0,
  [string]$Query = '',
  [string]$Title = '',
  [string]$Category = '',
  [string]$Tags = '',
  [string]$Content = '',
  [string]$ContentFile = '',
  [string]$FilterCategory = '',
  [int]$Limit = 20,
  [int]$Offset = 0,
  [int]$TopK = 10,
  [string]$BaseUrl = '',
  [switch]$Force
)

$ErrorActionPreference = 'Stop'

if (-not $BaseUrl) {
  if ($env:MEMORY_HUB_BASE) { $BaseUrl = $env:MEMORY_HUB_BASE } else { $BaseUrl = 'http://127.0.0.1:8765' }
}
$BaseUrl = $BaseUrl.TrimEnd('/')

function Get-MemHubKey {
  if (-not [string]::IsNullOrWhiteSpace($env:MEMORY_HUB_KEY)) { return $env:MEMORY_HUB_KEY.Trim() }

  $candidates = @(
    (Join-Path $env:USERPROFILE '.memory-hub\api-key.txt'),
    (Join-Path (Split-Path -Parent $PSScriptRoot) 'data\API_KEY.txt')
  )
  foreach ($p in $candidates) {
    if (Test-Path -LiteralPath $p) {
      $line = Get-Content -LiteralPath $p -Encoding UTF8 | Select-Object -First 1
      if (-not [string]::IsNullOrWhiteSpace($line)) { return $line.Trim() }
    }
  }
  return $null
}

$key = Get-MemHubKey
if (-not $key) {
  Write-Error ('找不到访问密钥。设置环境变量 MEMORY_HUB_KEY，或把密钥写到 ' + (Join-Path $env:USERPROFILE '.memory-hub\api-key.txt') + ' 的首行。')
  exit 2
}

$headers = @{ Authorization = ('Bearer ' + $key) }

# PowerShell 5.1 的 Invoke-RestMethod 会把 UTF-8 响应当 ISO-8859-1 解码，中文全乱；
# 这里统一取原始字节再按 UTF-8 解码。
function Invoke-MemHub {
  param([string]$Method, [string]$Path, $Payload)

  $req = @{
    Uri             = $BaseUrl + $Path
    Method          = $Method
    Headers         = $headers
    UseBasicParsing = $true
    TimeoutSec      = 30
  }
  if ($null -ne $Payload) {
    $json = $Payload | ConvertTo-Json -Depth 6 -Compress
    $req.Body = [System.Text.Encoding]::UTF8.GetBytes($json)
    $req.ContentType = 'application/json; charset=utf-8'
  }

  try {
    $resp = Invoke-WebRequest @req
  } catch {
    $status = 0
    $detail = ''
    if ($null -ne $_.Exception.Response) {
      $status = [int]$_.Exception.Response.StatusCode
      try {
        $stream = $_.Exception.Response.GetResponseStream()
        if ($null -ne $stream) {
          $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
          $detail = $reader.ReadToEnd()
          $reader.Close()
        }
      } catch { }
    }
    if ($status -eq 0) {
      Write-Error ('连不上 Memory Hub：' + $BaseUrl + '。服务没启动，或者地址/端口不对。')
      exit 2
    }
    if ($status -eq 401) {
      Write-Error 'HTTP 401：密钥无效或已轮换。更新 MEMORY_HUB_KEY 或 .memory-hub\api-key.txt。'
      exit 2
    }
    if ([string]::IsNullOrWhiteSpace($detail) -and $null -ne $_.ErrorDetails) { $detail = $_.ErrorDetails.Message }
    Write-Error ('HTTP ' + $status + '：' + $detail)
    exit 1
  }

  $bytes = $resp.RawContentStream.ToArray()
  $text = [System.Text.Encoding]::UTF8.GetString($bytes)
  if ([string]::IsNullOrWhiteSpace($text)) { return $null }
  return ($text | ConvertFrom-Json)
}

# Get-Content -Raw 返回的字符串带着 PSPath 等扩展属性，ConvertTo-Json 会把它们一起序列化，
# 必须走 File.ReadAllText 拿干净的字符串。
function Get-NoteBody {
  if (-not [string]::IsNullOrWhiteSpace($ContentFile)) {
    if (-not (Test-Path -LiteralPath $ContentFile)) { Write-Error ('ContentFile 不存在：' + $ContentFile); exit 1 }
    return [System.IO.File]::ReadAllText($ContentFile, [System.Text.Encoding]::UTF8)
  }
  return $Content
}

function Split-MemHubTags {
  param([string]$raw)
  if ([string]::IsNullOrWhiteSpace($raw)) { return @() }
  return @(($raw -split '[,，]') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Format-MemHubTags {
  param($t)
  if ($t -and @($t).Count -gt 0) { return ' tags=' + (@($t) -join ',') }
  return ''
}

switch ($Action) {

  'list' {
    $path = '/v1/notes?limit=' + $Limit + '&offset=' + $Offset
    if (-not [string]::IsNullOrWhiteSpace($FilterCategory)) {
      $path = $path + '&category=' + [uri]::EscapeDataString($FilterCategory)
    }
    $r = Invoke-MemHub -Method 'GET' -Path $path
    if (-not $r) { '(空)'; break }
    foreach ($n in $r) {
      '#{0} [{1}] {2}{3}' -f $n.id, $n.category, $n.title, (Format-MemHubTags $n.tags)
    }
    'count=' + @($r).Count
  }

  'get' {
    if ($Id -le 0) { Write-Error 'get 需要 -Id'; exit 1 }
    $n = Invoke-MemHub -Method 'GET' -Path ('/v1/notes/' + $Id)
    '#{0} [{1}] {2}{3}' -f $n.id, $n.category, $n.title, (Format-MemHubTags $n.tags)
    'updated=' + $n.updated_at + ' path=' + $n.path
    ''
    $n.content
  }

  'search' {
    if ([string]::IsNullOrWhiteSpace($Query)) { Write-Error 'search 需要 -Query'; exit 1 }
    $r = Invoke-MemHub -Method 'POST' -Path '/v1/search' -Payload @{ q = $Query; top_k = $TopK }
    'mode=' + $r.mode + ' total=' + $r.total
    foreach ($n in $r.results) {
      $score = ''
      if ($null -ne $n.score) { $score = ' score=' + ([math]::Round([double]$n.score, 4)).ToString() }
      '#{0} [{1}] {2}{3}{4}' -f $n.id, $n.category, $n.title, (Format-MemHubTags $n.tags), $score
    }
  }

  'save' {
    if ([string]::IsNullOrWhiteSpace($Title)) { Write-Error 'save 需要 -Title'; exit 1 }
    $body = Get-NoteBody
    if ([string]::IsNullOrWhiteSpace($body)) { Write-Error 'save 需要 -ContentFile 或 -Content'; exit 1 }
    $cat = $Category
    if ([string]::IsNullOrWhiteSpace($cat)) { $cat = 'inbox' }
    $r = Invoke-MemHub -Method 'POST' -Path '/v1/notes' -Payload @{
      title    = $Title
      category = $cat
      tags     = @(Split-MemHubTags $Tags)
      content  = $body
    }
    'OK id=' + $r.id + ' path=' + $r.path
  }

  'update' {
    if ($Id -le 0) { Write-Error 'update 需要 -Id'; exit 1 }
    $cur = Invoke-MemHub -Method 'GET' -Path ('/v1/notes/' + $Id)
    $body = Get-NoteBody
    if ([string]::IsNullOrWhiteSpace($body)) { $body = $cur.content }
    $cat = $cur.category
    if (-not [string]::IsNullOrWhiteSpace($Category)) { $cat = $Category }
    $newTitle = $cur.title
    if (-not [string]::IsNullOrWhiteSpace($Title)) { $newTitle = $Title }
    $tagList = @($cur.tags)
    if (-not [string]::IsNullOrWhiteSpace($Tags)) { $tagList = @(Split-MemHubTags $Tags) }
    $r = Invoke-MemHub -Method 'PUT' -Path ('/v1/notes/' + $Id) -Payload @{
      title    = $newTitle
      category = $cat
      tags     = @($tagList)
      content  = $body
    }
    'OK updated id=' + $r.id + ' updated=' + $r.updated_at
  }

  'delete' {
    if ($Id -le 0) { Write-Error 'delete 需要 -Id'; exit 1 }
    if (-not $Force) {
      Write-Error ('删除不可撤销。确认要删 № ' + $Id + ' 时加 -Force 再执行一次。')
      exit 1
    }
    Invoke-MemHub -Method 'DELETE' -Path ('/v1/notes/' + $Id) | Out-Null
    'OK deleted id=' + $Id
  }
}
