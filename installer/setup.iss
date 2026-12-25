; The Windows installer. Built by installer/build.py.
; One screen and one button: no admin rights, no folder question, and SkillBot opens at the end.

[Setup]
AppId={{6B0E2B5C-6C0B-4C5E-9C0C-3B1C7D5A8E21}
AppName=SkillBot
AppVersion={#Version}
AppPublisher=SkillBot
VersionInfoVersion={#Version}
DefaultDirName={autopf}\SkillBot
PrivilegesRequired=lowest
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableFinishedPage=yes
WizardStyle=modern dynamic
SetupIconFile=..\app\ui\skillbot.ico
WizardSmallImageFile=logo.png
WizardSmallImageFileDynamicDark=logo.png
UninstallDisplayIcon={app}\SkillBot.exe
OutputDir=..\dist
OutputBaseFilename=SkillBot-Setup
Compression=lzma2
SolidCompression=yes

[Messages]
SetupWindowTitle=SkillBot
WizardReady=Install SkillBot
ReadyLabel1=SkillBot answers questions in your Discord server from your project's own docs.
ReadyLabel2b=Once you have set it up, it starts by itself whenever you sign in. You can turn that off in SkillBot at any time.

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\SkillBot\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Microsoft's own installer for WebView2, which shows SkillBot's window. Windows 11 already has it.
Source: "https://go.microsoft.com/fwlink/p/?LinkId=2124703"; DestDir: "{tmp}"; DestName: "WebView2Setup.exe"; ExternalSize: 2000000; Flags: external download ignoreversion deleteafterinstall; Check: NeedsWebView2

[Icons]
Name: "{autoprograms}\SkillBot"; Filename: "{app}\SkillBot.exe"

[Run]
Filename: "{tmp}\WebView2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft WebView2..."; Check: NeedsWebView2
Filename: "{app}\SkillBot.exe"; Flags: nowait

[UninstallRun]
Filename: "{app}\SkillBot.exe"; Parameters: "--remove"; RunOnceId: "Remove"

[Code]
const
  WebView2 = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2(RootKey: Integer; Key: String): Boolean;
var
  Installed: String;
begin
  Result := RegQueryStringValue(RootKey, Key, 'pv', Installed) and (Installed <> '') and (Installed <> '0.0.0.0');
end;

function NeedsWebView2: Boolean;
begin
  Result := not (HasWebView2(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2) or HasWebView2(HKCU, 'Software\' + WebView2));
end;

{ Close a running SkillBot, so an update can replace its files. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\SkillBot.exe')) then
    Exec(ExpandConstant('{app}\SkillBot.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;
