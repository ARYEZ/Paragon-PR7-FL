; Paragon PR7-FL installer (Inno Setup 6): writes disk images to USB drives and SD cards, the way balenaEtcher does.
;   iscc /DAppVersion=0.1.0 installer\pr7fl.iss      (after pyinstaller pr7fl.spec has made dist\PR7-FL)
;
; Per-user (no admin rights) into %LOCALAPPDATA%\Programs\PR7-FL, with a Start menu entry. Writing to a drive
; asks Windows for administrator rights each time (a separate helper, PR7-FL.exe --helper); nothing runs in the
; background and nothing is registered.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; AppId is permanent: it's how a new version finds and upgrades the installed one. Never change it.
AppId={{27ED6BE8-0F83-4438-99E5-9C1307D1112E}
AppName=Paragon PR7-FL
AppVersion={#AppVersion}
AppVerName=Paragon PR7-FL {#AppVersion}
AppPublisher=Paragon
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={autopf}\PR7-FL
DefaultGroupName=Paragon PR7-FL
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UsePreviousTasks=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=PR7-FL-Setup-{#AppVersion}
SetupIconFile=..\pr7fl\icons\app.ico
UninstallDisplayIcon={app}\PR7-FL.exe
UninstallDisplayName=Paragon PR7-FL
WizardStyle=modern
WizardImageFile=wizard-large-1x.bmp,wizard-large-2x.bmp
WizardSmallImageFile=wizard-small-1x.bmp,wizard-small-2x.bmp
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\PR7-FL\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\Paragon PR7-FL"; Filename: "{app}\PR7-FL.exe"; Comment: "Write disk images to USB drives and SD cards"
Name: "{autodesktop}\Paragon PR7-FL"; Filename: "{app}\PR7-FL.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PR7-FL.exe"; Description: "{cm:LaunchProgram,Paragon PR7-FL}"; Flags: nowait postinstall skipifsilent
; Updates (Check for updates runs this installer with /SILENT /relaunch=1): start PR7-FL again when done.
Filename: "{app}\PR7-FL.exe"; Flags: nowait runasoriginaluser; Check: Relaunch

[Code]
// True only when the updater asked for it (/relaunch=1): normal and CI installs behave as before.
function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:relaunch|0}') = '1';
end;
