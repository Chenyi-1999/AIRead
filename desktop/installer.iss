#define AppVersion "1.7.1"
[Setup]
AppId={{F51A5E9A-1538-4D8C-8D5C-2E1A32B527AF}
AppName=声间 · 有声书工作室
AppVersion={#AppVersion}
AppPublisher=AIRead Studio
DefaultDirName={localappdata}\Programs\AIReadStudio
DefaultGroupName=声间
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\AIReadStudio.exe
SetupIconFile=studio.ico
OutputDir={#Output}
OutputBaseFilename=声间有声书工作室-{#AppVersion}-Setup-x64
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
CloseApplications=yes
UsePreviousLanguage=no
[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"
[Files]
Source: "{#Bundle}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "{#Native}\*"; DestDir: "{app}\_internal\desktop\runtime\payload\qwen"; Flags: recursesubdirs ignoreversion
Source: "{#SourcePath}\runtime\licenses\*"; DestDir: "{app}\licenses"; Flags: recursesubdirs ignoreversion
Source: "{#Media}"; DestDir: "{app}\_internal\desktop\media"; DestName: "ffmpeg.exe"; Flags: ignoreversion
Source: "{#WebviewSetup}"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedsWebView
; A chapter delivery can include these three offline weights beside Setup.
; Models verifies the installed bytes against its pinned manifest at startup.
Source: "{src}\models\qwen-talker-1.7b-base-Q4_K_M.gguf"; DestDir: "{code:ModelsDir}"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall
Source: "{src}\models\qwen-talker-1.7b-voicedesign-Q4_K_M.gguf"; DestDir: "{code:ModelsDir}"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall
Source: "{src}\models\qwen-tokenizer-12hz-Q8_0.gguf"; DestDir: "{code:ModelsDir}"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsneveruninstall
[Icons]
Name: "{group}\声间有声书工作室"; Filename: "{app}\AIReadStudio.exe"
Name: "{autodesktop}\声间有声书工作室"; Filename: "{app}\AIReadStudio.exe"; Tasks: desktopicon
[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; Check: NeedsWebView; StatusMsg: "正在安装微软 WebView2 桌面组件…"; Flags: waituntilterminated
Filename: "{app}\AIReadStudio.exe"; Description: "打开声间有声书工作室"; Flags: postinstall nowait skipifsilent
[Code]
function ModelsDir(Param: String): String;
var
  Home: String;
  Stored: TArrayOfString;
begin
  Home := GetEnv('AIREAD_DESKTOP_HOME');
  if Home = '' then
    Home := ExpandConstant('{localappdata}\AIReadStudio');
  if LoadStringsFromFile(AddBackslash(Home) + 'model-path.txt', Stored) then
    if GetArrayLength(Stored) = 1 then
      if Trim(Stored[0]) <> '' then
      begin
        Result := Trim(Stored[0]);
        Exit;
      end;
  Result := GetEnv('AIREAD_MODELS');
  if Result = '' then
    Result := AddBackslash(Home) + 'models';
end;

function NeedsWebView: Boolean;
var
  Version: String;
  Key: String;
begin
  Key := 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := not ((RegQueryStringValue(HKLM32, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')) or
                 (RegQueryStringValue(HKCU, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')));
end;
