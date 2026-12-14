; One user installation; device/account credentials are never installer inputs.
#ifndef SourceDir
  #error SourceDir must identify the reviewed frozen distribution
#endif
#ifndef ReleaseVersion
  #define ReleaseVersion "0.1.0"
#endif
[Setup]
AppId={{D38B9D14-C688-4DF0-9C82-AF8708F0454A}
AppName=GREAT Connector
AppVersion={#ReleaseVersion}
AppPublisher=GREAT Assistant
DefaultDirName={localappdata}\Programs\GREAT\Connector
DefaultGroupName=GREAT Connector
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=GREAT-Connector-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{code:VersionDirectory}\GREAT-Connector.exe
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Tasks]
Name: "autostart"; Description: "Connect automatically when I sign in to Windows"; GroupDescription: "Connection options:"

[Files]
; Even a same-version repair gets a new directory: the working version is never
; overwritten before the new runtime passes its installed-location self-check.
Source: "{#SourceDir}\*"; DestDir: "{app}\{code:VersionDirectory}"; Flags: ignoreversion recursesubdirs createallsubdirs

; Protocol, startup and shortcut changes are performed together by the guarded
; activation function below, not by declarative sections before ssPostInstall.

[Run]
Filename: "{app}\{code:VersionDirectory}\GREAT-Connector.exe"; Description: "Open GREAT Connector"; Flags: nowait postinstall skipifsilent; Check: OfferFirstLaunch
Filename: "{app}\{code:VersionDirectory}\GREAT-Connector.exe"; Parameters: "--background"; Flags: nowait; Check: RestartNewVersion

[UninstallDelete]
Type: files; Name: "{group}\GREAT Connector.lnk"

[Code]
const
  StateKey = 'Software\GREATAgent\Connector';
  ProtocolKey = 'Software\Classes\great-assistant';
  CommandKey = 'Software\Classes\great-assistant\shell\open\command';
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RunName = 'GREAT Connector';
  LegacyRunName = 'GREATConnector';

var
  CandidateVersion: String;
  PendingSnapshot: String;
  SnapshotDirectory: String;
  PriorExecutable: String;
  PriorCurrentVersion: String;
  ActivationSucceeded: Boolean;
  ActivationFailed: Boolean;
  SnapshotCaptured: Boolean;
  RestoreSucceeded: Boolean;

function RestartRequested(): Boolean;
begin
  Result := ExpandConstant('{param:RESTARTCONNECTOR|0}') = '1';
end;

function VersionDirectory(Param: String): String;
begin
  if CandidateVersion = '' then
    // Runtime Pascal takes Char separators; empty strings compile but fail
    // with Type Mismatch when Setup expands the destination directory.
    CandidateVersion := '{#ReleaseVersion}-' + GetDateTimeString('yyyymmddhhnnsszzz', #0, #0);
  Result := CandidateVersion;
end;

function OfferFirstLaunch(): Boolean;
begin
  Result := ActivationSucceeded and not RestartRequested();
end;

function RestartNewVersion(): Boolean;
begin
  Result := ActivationSucceeded and RestartRequested();
end;

function Quote(const Value: String): String;
begin
  Result := '"' + Value + '"';
end;

function InstalledExecutable(): String;
begin
  Result := ExpandConstant('{app}\') + VersionDirectory('') + '\GREAT-Connector.exe';
end;

function IsOwnedExecutable(const Filename: String): Boolean;
var
  Base, Full: String;
begin
  Base := AddBackslash(ExpandFileName(ExpandConstant('{app}')));
  Full := ExpandFileName(Filename);
  Result := (CompareText(Copy(Full, 1, Length(Base)), Base) = 0) and
    (CompareText(ExtractFileName(Full), 'GREAT-Connector.exe') = 0) and FileExists(Full);
end;

function CommandExecutable(const Command: String): String;
var
  Ending: Integer;
begin
  Result := '';
  if Copy(Command, 1, 1) <> '"' then Exit;
  // Pascal Script Pos can return a byte offset for a Unicode path. Copy uses
  // character positions, so mixing them leaves a trailing quote on Chinese
  // paths and makes an owned executable look absent during uninstall.
  Ending := 2;
  while Ending <= Length(Command) do begin
    if Copy(Command, Ending, 1) = '"' then Break;
    Ending := Ending + 1;
  end;
  if (Ending > Length(Command)) or (Ending = 2) then Exit;
  Result := Copy(Command, 2, Ending - 2);
  if not IsOwnedExecutable(Result) then Result := '';
end;

// INI APIs strip matching outer quotes from strings. Hex-encoded UTF-8
// preserves quoted commands and Unicode paths exactly across rollback.
function EncodeSnapshotValue(const Value: String): String;
var
  Bytes: AnsiString;
  I: Integer;
begin
  Bytes := Utf8Encode(Value);
  Result := 'utf8hex:';
  for I := 1 to Length(Bytes) do
    Result := Result + Format('%.2x', [Ord(Bytes[I])]);
end;

function DecodeSnapshotValue(const Value: String): String;
var
  Bytes: AnsiString;
  Encoded: String;
  I: Integer;
begin
  // Older recovery journals stored raw strings. Keep their format readable.
  if Copy(Value, 1, 8) <> 'utf8hex:' then begin
    Result := Value;
    Exit;
  end;
  Encoded := Copy(Value, 9, Length(Value));
  if Length(Encoded) mod 2 <> 0 then RaiseException('Invalid update recovery value.');
  SetLength(Bytes, Length(Encoded) div 2);
  for I := 1 to Length(Bytes) do
    Bytes[I] := Chr(StrToInt('$' + Copy(Encoded, (I - 1) * 2 + 1, 2)));
  Result := Utf8Decode(Bytes);
end;

function SetSnapshotString(const Section, Key, Value, Filename: String): Boolean;
begin
  Result := SetIniString(Section, Key, EncodeSnapshotValue(Value), Filename);
end;

function GetSnapshotString(const Section, Key, DefaultValue, Filename: String): String;
begin
  Result := DecodeSnapshotValue(GetIniString(Section, Key, DefaultValue, Filename));
end;

procedure SaveRegistryValue(const LabelName, Key, Name: String);
var
  Value: String;
  Exists: Boolean;
begin
  Exists := RegQueryStringValue(HKCU, Key, Name, Value);
  if not SetIniBool(LabelName, 'Exists', Exists, PendingSnapshot) then
    RaiseException('Cannot save the previous installation state.');
  if not SetSnapshotString(LabelName, 'Value', Value, PendingSnapshot) then
    RaiseException('Cannot save the previous installation state.');
end;

function RestoreRegistryValue(const LabelName, Key, Name: String): Boolean;
begin
  if GetIniBool(LabelName, 'Exists', False, PendingSnapshot) then
    Result := RegWriteStringValue(HKCU, Key, Name,
      GetSnapshotString(LabelName, 'Value', '', PendingSnapshot))
  else begin
    Result := True;
    if RegValueExists(HKCU, Key, Name) then Result := RegDeleteValue(HKCU, Key, Name);
  end;
end;

function RestoreSnapshot(): Boolean;
var
  Shortcut, Backup: String;
begin
  Result := True;
  if not RestoreRegistryValue('CurrentVersion', StateKey, 'CurrentVersion') then Result := False;
  if not RestoreRegistryValue('PreviousCurrentVersion', StateKey, 'PreviousCurrentVersion') then Result := False;
  if not RestoreRegistryValue('CurrentExecutable', StateKey, 'CurrentExecutable') then Result := False;
  if not RestoreRegistryValue('ProtocolName', ProtocolKey, '') then Result := False;
  if not RestoreRegistryValue('ProtocolFlag', ProtocolKey, 'URL Protocol') then Result := False;
  if not RestoreRegistryValue('ProtocolCommand', CommandKey, '') then Result := False;
  if not RestoreRegistryValue('Startup', RunKey, RunName) then Result := False;
  if not RestoreRegistryValue('LegacyStartup', RunKey, LegacyRunName) then Result := False;
  Shortcut := ExpandConstant('{group}\GREAT Connector.lnk');
  Backup := GetSnapshotString('Shortcut', 'Backup', '', PendingSnapshot);
  if GetIniBool('Shortcut', 'Exists', False, PendingSnapshot) then begin
    if not FileCopy(Backup, Shortcut, False) then Result := False;
  end else if FileExists(Shortcut) then begin
    if not DeleteFile(Shortcut) then Result := False;
  end;
  if Result then Log('Previous connector entry points restored.')
  else Log('Some previous connector entry points could not be restored; recovery journal retained.');
end;

procedure CaptureSnapshot();
var
  Command, Shortcut, Backup: String;
begin
  SaveRegistryValue('CurrentVersion', StateKey, 'CurrentVersion');
  SaveRegistryValue('PreviousCurrentVersion', StateKey, 'PreviousCurrentVersion');
  SaveRegistryValue('CurrentExecutable', StateKey, 'CurrentExecutable');
  SaveRegistryValue('ProtocolName', ProtocolKey, '');
  SaveRegistryValue('ProtocolFlag', ProtocolKey, 'URL Protocol');
  SaveRegistryValue('ProtocolCommand', CommandKey, '');
  SaveRegistryValue('Startup', RunKey, RunName);
  SaveRegistryValue('LegacyStartup', RunKey, LegacyRunName);
  PriorExecutable := GetSnapshotString('CurrentExecutable', 'Value', '', PendingSnapshot);
  if not IsOwnedExecutable(PriorExecutable) then begin
    Command := GetSnapshotString('ProtocolCommand', 'Value', '', PendingSnapshot);
    PriorExecutable := CommandExecutable(Command);
  end;
  PriorCurrentVersion := GetSnapshotString('CurrentVersion', 'Value', '', PendingSnapshot);
  if (PriorCurrentVersion = '') and (PriorExecutable <> '') then
    PriorCurrentVersion := ExtractFileName(ExtractFileDir(PriorExecutable));
  if not SetSnapshotString('Recovery', 'PreviousExecutable', PriorExecutable, PendingSnapshot) or
     not SetSnapshotString('Recovery', 'PreviousCurrentVersion', PriorCurrentVersion, PendingSnapshot) or
     not SetIniBool('Recovery', 'RestartPrevious', RestartRequested(), PendingSnapshot) then
    RaiseException('Cannot save previous connector recovery metadata.');
  Shortcut := ExpandConstant('{group}\GREAT Connector.lnk');
  Backup := SnapshotDirectory + '\previous-shortcut.lnk';
  if not SetIniBool('Shortcut', 'Exists', FileExists(Shortcut), PendingSnapshot) or
     not SetSnapshotString('Shortcut', 'Backup', Backup, PendingSnapshot) then
    RaiseException('Cannot save the previous shortcut recovery metadata.');
  if FileExists(Shortcut) and not FileCopy(Shortcut, Backup, False) then
    RaiseException('Cannot preserve the previous Start menu shortcut.');
  if not SetIniBool('Recovery', 'Complete', True, PendingSnapshot) then
    RaiseException('Cannot finish the update recovery snapshot.');
  SnapshotCaptured := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  PendingSnapshot := ExpandConstant('{app}\update-state\pending.ini');
  try
    if FileExists(PendingSnapshot) then begin
      if GetIniBool('Recovery', 'Complete', False, PendingSnapshot) and
         not GetIniBool('Recovery', 'Committed', False, PendingSnapshot) then begin
        if not RestoreSnapshot() then
          RaiseException('An interrupted update could not restore its previous entry points.');
      end;
      if not DeleteFile(PendingSnapshot) then
        RaiseException('Cannot finish recovery of the previous update.');
    end;
    SnapshotDirectory := ExpandConstant('{app}\update-state\') + VersionDirectory('');
    if DirExists(ExpandConstant('{app}\') + VersionDirectory('')) then
      RaiseException('The candidate version directory already exists. Please restart Setup.');
    if not ForceDirectories(SnapshotDirectory) then
      RaiseException('Cannot prepare the update recovery directory.');
    CaptureSnapshot();
  except
    Result := GetExceptionMessage();
  end;
end;

function RuntimeHealthCheck(): Boolean;
var
  Shell, HealthProcess: Variant;
  ReportFile, Report: String;
  ReportBytes: AnsiString;
  I: Integer;
begin
  Result := False;
  ReportFile := ExtractFileDir(InstalledExecutable()) + '\installer-self-check.json';
  try
    // The signed installer starts only its fixed, freshly installed executable.
    // WScript.Exec exposes a process handle without invoking cmd/PowerShell.
    // Its bounded stdout is the runtime's one-line offline self-check result.
    Shell := CreateOleObject('WScript.Shell');
    HealthProcess := Shell.Exec(Quote(InstalledExecutable()) + ' --self-check --result ' + Quote(ReportFile));
    for I := 1 to 450 do begin
      if HealthProcess.Status <> 0 then Break;
      Sleep(100);
    end;
    if HealthProcess.Status = 0 then begin
      HealthProcess.Terminate();
      Log('New runtime self-check exceeded 45 seconds; activation refused.');
      Exit;
    end;
    if HealthProcess.ExitCode <> 0 then Exit;
    if not LoadStringFromFile(ReportFile, ReportBytes) then Exit;
    Report := String(ReportBytes);
    StringChangeEx(Report, ' ', '', True);
    StringChangeEx(Report, #13, '', True);
    StringChangeEx(Report, #10, '', True);
    Result := (Pos('"status":"ok"', Report) > 0) and
      (Pos('"frozen":true', Report) > 0) and
      (Pos('"version":"{#ReleaseVersion}"', Report) > 0);
  except
    Log('New runtime self-check could not complete; activation refused.');
  end;
end;

procedure RequireRegistryWrite(const Key, Name, Value: String);
begin
  if not RegWriteStringValue(HKCU, Key, Name, Value) then
    RaiseException('Cannot update a connector entry point.');
end;

procedure ActivateNewVersion();
var
  NewExecutable, Shortcut: String;
begin
  NewExecutable := InstalledExecutable();
  RequireRegistryWrite(ProtocolKey, '', 'URL:GREAT Connector');
  RequireRegistryWrite(ProtocolKey, 'URL Protocol', '');
  RequireRegistryWrite(CommandKey, '', Quote(NewExecutable) + ' "%1"');
  if WizardIsTaskSelected('autostart') then
    RequireRegistryWrite(RunKey, RunName, Quote(NewExecutable) + ' --background')
  else if RegValueExists(HKCU, RunKey, RunName) then begin
    if not RegDeleteValue(HKCU, RunKey, RunName) then
      RaiseException('Cannot preserve the selected startup preference.');
  end;
  if RegValueExists(HKCU, RunKey, LegacyRunName) then begin
    if not RegDeleteValue(HKCU, RunKey, LegacyRunName) then
      RaiseException('Cannot replace the legacy startup entry.');
  end;
  if not ForceDirectories(ExpandConstant('{group}')) then
    RaiseException('Cannot create the Start menu directory.');
  Shortcut := CreateShellLink(ExpandConstant('{group}\GREAT Connector.lnk'),
    'GREAT Connector', NewExecutable, '', ExtractFileDir(NewExecutable), NewExecutable, 0, SW_SHOWNORMAL);
  if not FileExists(Shortcut) then RaiseException('Cannot update the Start menu shortcut.');
  RequireRegistryWrite(StateKey, 'PreviousCurrentVersion', PriorCurrentVersion);
  RequireRegistryWrite(StateKey, 'CurrentExecutable', NewExecutable);
  // Commit marker is written last, after all usable entry points succeeded.
  RequireRegistryWrite(StateKey, 'CurrentVersion', VersionDirectory(''));
  if not SetIniBool('Recovery', 'Committed', True, PendingSnapshot) then
    RaiseException('Cannot confirm the update transaction.');
  ActivationSucceeded := True;
end;

procedure FinishRecoveryJournal();
begin
  if FileExists(PendingSnapshot) then begin
    // Keep a diagnostic receipt and the old shortcut; remove only the pending
    // marker after a successful commit or verified restoration.
    if not FileCopy(PendingSnapshot, SnapshotDirectory + '\receipt.ini', False) then
      Log('Could not copy the update receipt; the installed version is unchanged.');
    if not DeleteFile(PendingSnapshot) then
      Log('Could not remove the pending recovery marker.');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
begin
  if CurStep = ssPostInstall then begin
    if not SnapshotCaptured then RaiseException('Missing update recovery state.');
    if RuntimeHealthCheck() then begin
      try
        ActivateNewVersion();
      except
        ActivationFailed := True;
        ActivationSucceeded := False;
        Log('Entry-point commit failed; restoring previous state.');
      end;
    end else ActivationFailed := True;
    if ActivationFailed then begin
      RestoreSucceeded := RestoreSnapshot();
      if RestoreSucceeded then FinishRecoveryJournal();
      WizardForm.FinishedLabel.Caption :=
        'The new connector did not pass installation checks. The previous connector entry points were restored where possible. ' +
        'Your account binding and source permissions were preserved. New diagnostic files were retained.';
      if RestartRequested() and IsOwnedExecutable(PriorExecutable) then
        Exec(PriorExecutable, '--background', ExtractFileDir(PriorExecutable), SW_HIDE, ewNoWait, ExitCode);
    end else FinishRecoveryJournal();
  end;
end;

function GetCustomSetupExitCode(): Integer;
begin
  if ActivationFailed then Result := 1 else Result := 0;
end;

procedure InitializeWizard();
begin
  // Preserve the actual prior startup choice, including changes made in the UI.
  if RegValueExists(HKCU, CommandKey, '') then begin
    if RegValueExists(HKCU, RunKey, RunName) or RegValueExists(HKCU, RunKey, LegacyRunName) then
      WizardSelectTasks('autostart')
    else WizardSelectTasks('');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command: String;
begin
  if CurUninstallStep = usUninstall then begin
    if RegQueryStringValue(HKCU, CommandKey, '', Command) and (CommandExecutable(Command) <> '') then
      RegDeleteKeyIncludingSubkeys(HKCU, ProtocolKey);
    if RegQueryStringValue(HKCU, RunKey, RunName, Command) and (CommandExecutable(Command) <> '') then
      RegDeleteValue(HKCU, RunKey, RunName);
    if RegQueryStringValue(HKCU, RunKey, LegacyRunName, Command) and (CommandExecutable(Command) <> '') then
      RegDeleteValue(HKCU, RunKey, LegacyRunName);
    RegDeleteValue(HKCU, StateKey, 'CurrentVersion');
    RegDeleteValue(HKCU, StateKey, 'PreviousCurrentVersion');
    RegDeleteValue(HKCU, StateKey, 'CurrentExecutable');
  end;
end;

// No UninstallDelete on %LOCALAPPDATA%\GREATAgent: reinstall/upgrade preserves
// binding and user scope. Revocation is an explicit action in the website.
