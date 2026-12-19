; Inno Setup script for GoodGlassSetup.exe. Built by scripts/build_installer.py, which passes:
;   /DAppVersion=2.0.0  /DPayload=<repo>\build\payload  (payload\app = code, models; payload\uv = uv.exe)
; GoodGlassSetup.exe /DATA="D:\GoodGlass data" chooses the data folder on a quiet first install.
; Per-user install, no admin: %LOCALAPPDATA%\GoodGlass unless another folder is chosen. The data folder (database,
; thumbnails, settings, image model) is the install folder's data\ unless another is chosen on its own page (then
; data-location.txt in the install folder says where; Settings > Move data can change it later). Installing and
; updating never touch it; uninstalling asks, and keeps it by default.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Payload
  #define Payload "..\..\build\payload"
#endif

[Setup]
AppId={{6B7C2F4E-9D1A-4E55-A0F3-3C8B2D7E1A90}
AppName=GoodGlass
AppVersion={#AppVersion}
AppPublisher=Joel Young
DefaultDirName={localappdata}\GoodGlass
; asked on a first install; an update goes where the last one went
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputBaseFilename=GoodGlassSetup
SetupIconFile={#Payload}\app\webui.ico
LicenseFile={#Payload}\app\LICENSE.txt
UninstallDisplayIcon={app}\app\webui.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no

[Messages]
WelcomeLabel2=This installs [name/ver] for you only (no admin needed).%n%nIt needs the internet and takes a few minutes the first time. Your photos aren't touched.

[Tasks]
Name: "desktopicon"; Description: "Add a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#Payload}\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#Payload}\uv\uv.exe"; DestDir: "{app}\uv"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\GoodGlass"; Filename: "{app}\venv\Scripts\pythonw.exe"; Parameters: """{app}\app\webui.py"" --open"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\webui.ico"
Name: "{userdesktop}\GoodGlass"; Filename: "{app}\venv\Scripts\pythonw.exe"; Parameters: """{app}\app\webui.py"" --open"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\webui.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\venv\Scripts\pythonw.exe"; Parameters: """{app}\app\webui.py"" --open"; WorkingDir: "{app}\app"; Description: "Open GoodGlass"; Flags: postinstall nowait skipifsilent
; after the Update button the app is started by CurStepChanged: entries here run before the libraries are set up

[UninstallDelete]
Type: files; Name: "{app}\setup-log.txt"
Type: files; Name: "{app}\setup-failed.txt"
; the MCP service's start-at-login shortcut (desktop.set_login_item, key "photo search")
Type: files; Name: "{userstartup}\GoodGlass photo search.lnk"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\app-old"
Type: filesandordirs; Name: "{app}\ffmpeg"
Type: filesandordirs; Name: "{app}\venv"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\cache"
Type: filesandordirs; Name: "{app}\uv"

[Code]
var
  DataPage: TInputDirWizardPage;
  DataPageShown: Boolean;
  DataDefault: String;
  Installing, Started: Boolean;

function GetDriveType(lpRootPathName: String): Cardinal;
  external 'GetDriveTypeW@kernel32.dll stdcall';

function IsUpdating: Boolean;
begin
  Result := ExpandConstant('{param:UPDATING|}') <> '' ;
  if not Result then
    Result := Pos('/UPDATING', UpperCase(GetCmdTail)) > 0;
end;

function PsQuote(S: String): String;
begin
  { for a PowerShell '...' string }
  Result := S;
  StringChangeEx(Result, '''', '''''', True);
end;

function Trimmed(S: String): String;
begin
  Result := Trim(S);
  { a BOM, read as one character or as its three bytes }
  if Copy(Result, 1, 1) = #$FEFF then Delete(Result, 1, 1);
  if Copy(Result, 1, 3) = #$EF#$BB#$BF then Delete(Result, 1, 3);
  Result := Trim(Result);
end;

function DataFolder(App: String): String;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  { where the GoodGlass installed in App keeps its data: data-location.txt if it's there, else App\data }
  Result := AddBackslash(App) + 'data';
  if LoadStringsFromFile(AddBackslash(App) + 'data-location.txt', Lines) then
    for I := 0 to GetArrayLength(Lines) - 1 do
      if Trimmed(Lines[I]) <> '' then
      begin
        Result := RemoveBackslashUnlessRoot(Trimmed(Lines[I]));
        Exit;
      end;
end;

function InsideOrSame(P, F: String): Boolean;
begin
  P := Lowercase(RemoveBackslashUnlessRoot(P));
  F := Lowercase(RemoveBackslashUnlessRoot(F));
  Result := (P = F) or (Pos(AddBackslash(F), P) = 1);
end;

function JsonEscaped(S: String): String;
var
  I: Integer;
  C: Char;
begin
  { a path as Python's json.dumps writes it (ASCII only), so it can be found in locations.json }
  Result := '';
  for I := 1 to Length(S) do
  begin
    C := S[I];
    if C = '\' then Result := Result + '\\'
    else if C = '"' then Result := Result + '\"'
    else if Ord(C) > 127 then Result := Result + '\u' + Lowercase(Format('%.4x', [Ord(C)]))
    else Result := Result + C;
  end;
end;

function NamedIn(D, JsonFile: String): Boolean;
var
  Json: AnsiString;
  E, J: String;
begin
  { does this list of photo folders name D, or a folder inside it? }
  Result := False;
  if LoadStringFromFile(AddBackslash(D) + JsonFile, Json) then
  begin
    J := Lowercase(String(Json));
    E := Lowercase(JsonEscaped(D));
    Result := (Pos('"' + E + '"', J) > 0) or (Pos('"' + E + '\\', J) > 0);
  end;
end;

function DataDeleteProblem(D, App: String): String;
begin
  { why the data folder D mustn't be deleted, or '': only GoodGlass's own library folder, never a drive, the user's
    folder (or one around it), a folder without GoodGlass's database, or one holding photos GoodGlass indexes }
  Result := '';
  D := RemoveBackslashUnlessRoot(D);
  if (Length(D) <= 3) or InsideOrSame(GetEnv('USERPROFILE'), D) or InsideOrSame(ExpandConstant('{win}'), D) or
     (CompareText(D, ExpandConstant('{userdocs}')) = 0) or (CompareText(D, ExpandConstant('{userpics}')) = 0) or
     (CompareText(D, ExpandConstant('{userdesktop}')) = 0) then
    Result := 'it isn''t GoodGlass''s own library folder'
  else if not FileExists(AddBackslash(D) + 'media-index.db') and (CompareText(D, AddBackslash(App) + 'data') <> 0) then
    Result := 'it doesn''t look like GoodGlass''s library folder (there''s no media-index.db in it)'
  else if NamedIn(D, 'locations.json') or NamedIn(D, 'shoots.json') then
    Result := 'it holds photos GoodGlass indexes';
end;

function AlreadyInstalled(App: String): Boolean;
begin
  Result := DirExists(AddBackslash(App) + 'venv') or FileExists(AddBackslash(App) + 'data-location.txt') or
            DirExists(AddBackslash(App) + 'data');
end;

function IsEmptyFolder(Dir: String): Boolean;
var
  F: TFindRec;
begin
  Result := True;
  if FindFirst(AddBackslash(Dir) + '*', F) then
  try
    repeat
      if (F.Name <> '.') and (F.Name <> '..') then
      begin
        Result := False;
        Exit;
      end;
    until not FindNext(F);
  finally
    FindClose(F);
  end;
end;

procedure InitializeWizard;
begin
  DataPage := CreateInputDirPage(wpSelectDir, 'Where to keep your library',
    'The index, previews, settings and the image model (a few GB, more for a big library)',
    'GoodGlass keeps what it learns about your photos in this folder. Your photos and videos stay where they are.' + #13#10#13#10 +
    'Choose a drive with room to spare (not a network drive or a Google Drive or OneDrive folder). You can move it later in Settings.',
    False, '');
  DataPage.Add('');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { an update, or installing again over a copy that has its data: the data stays where it is }
  Result := (PageID = DataPage.ID) and (IsUpdating or AlreadyInstalled(WizardDirValue));
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = DataPage.ID then
  begin
    { follows the install folder until it's changed by hand }
    if (DataPage.Values[0] = '') or (CompareText(DataPage.Values[0], DataDefault) = 0) then
    begin
      DataDefault := AddBackslash(WizardDirValue) + 'data';
      DataPage.Values[0] := DataDefault;
    end;
    DataPageShown := True;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  D, Low: String;
begin
  Result := True;
  if CurPageID <> DataPage.ID then Exit;
  D := RemoveBackslashUnlessRoot(Trim(DataPage.Values[0]));
  Low := Lowercase(D);
  if (Pos('google drive', Low) > 0) or (Pos('my drive', Low) > 0) or (Pos('onedrive', Low) > 0) or
     (Pos('dropbox', Low) > 0) or (Copy(D, 1, 2) = '\\') or
     (GetDriveType(AddBackslash(ExtractFileDrive(D))) = 4) then
  begin
    MsgBox('Choose a folder on a drive connected to this PC that isn''t synced to the cloud: syncing (or a network) can damage the index while GoodGlass uses it.', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  { a folder with other things in it (or a whole drive) gets a "GoodGlass data" folder of its own,
    unless it's a GoodGlass library already, which carries on }
  if DirExists(D) and not FileExists(AddBackslash(D) + 'media-index.db') and
     ((Length(D) <= 3) or not IsEmptyFolder(D)) then
    D := AddBackslash(D) + 'GoodGlass data';
  DataPage.Values[0] := D;
end;

function DataChoice: String;
begin
  { the data folder chosen for this install, or '' to leave it as it is }
  Result := Trim(ExpandConstant('{param:DATA|}'));
  if (Result = '') and DataPageShown then
    Result := Trim(DataPage.Values[0]);
  if Result <> '' then
    Result := RemoveBackslashUnlessRoot(Result);
end;

procedure QuitRunningApp;
var
  Code: Integer;
begin
  { A running copy holds venv\Scripts\pythonw.exe open, which the library setup must replace. Ask the app to quit
    (it stops its own index run), then stop anything still running from this install: the MCP service (started by
    the app or at login), a copy an AI app started over stdio, an index run. Nothing outside the install folder is touched. }
  Exec('powershell.exe', '-NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -Method Post -Headers @{''X-Media-Index''=''1''} http://127.0.0.1:8000/api/quit | Out-Null; Start-Sleep 2 } catch {}; ' +
       '$here = ''' + PsQuote(RemoveBackslash(ExpandConstant('{app}'))) + '''; Get-Process | Where-Object { $_.Path -and ($_.Path -like ($here + ''\venv\*'') -or $_.Path -like ($here + ''\python\*'')) } | Stop-Process -Force -ErrorAction SilentlyContinue; Start-Sleep 1"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function MoveContents(Src, Dst: String): Boolean;
var
  F: TFindRec;
  Names: TStringList;
  I, J: Integer;
begin
  { Moves what's in a folder rather than the folder: the app starts this installer from its own app folder, and Windows
    won't rename a folder that's some program's current one. All of it moves, or none. }
  Result := ForceDirectories(Dst);
  if not Result then Exit;
  Names := TStringList.Create;
  try
    if FindFirst(Src + '\*', F) then
    try
      repeat
        if (F.Name <> '.') and (F.Name <> '..') then Names.Add(F.Name);
      until not FindNext(F);
    finally
      FindClose(F);
    end;
    for I := 0 to Names.Count - 1 do
      if not RenameFile(Src + '\' + Names[I], Dst + '\' + Names[I]) then
      begin
        Log('Couldn''t move ' + Src + '\' + Names[I]);
        for J := I - 1 downto 0 do
          RenameFile(Dst + '\' + Names[J], Src + '\' + Names[J]);
        Result := False;
        Exit;
      end;
  finally
    Names.Free;
  end;
end;

procedure PutOldAppBack;
var
  App, Old: String;
begin
  { the last version's code, kept in app-old until the new one is known to work }
  App := ExpandConstant('{app}\app');
  Old := ExpandConstant('{app}\app-old');
  if not FileExists(Old + '\webui.py') then Exit;
  DelTree(App + '\*', False, True, True);
  if MoveContents(Old, App) then
  begin
    RemoveDir(Old);
    Log('Put the last version back');
  end
  else
    Log('Couldn''t put the last version back: it''s in ' + Old);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  App, Old: String;
begin
  QuitRunningApp;
  Installing := True;
  Result := '';
  App := ExpandConstant('{app}\app');
  Old := ExpandConstant('{app}\app-old');
  if not FileExists(App + '\webui.py') then
  begin
    PutOldAppBack;  { an install that was cut off half way }
    if not FileExists(App + '\webui.py') then Exit;
  end;
  DelTree(Old, True, True, True);
  if not MoveContents(App, Old) then
  begin
    Result := 'GoodGlass is still in use. Quit it (and any AI app using its photo search), then try again.';
    SaveStringToFile(ExpandConstant('{app}\setup-failed.txt'), Result, False);
  end;
end;

procedure StartApp;
var
  Code: Integer;
begin
  { the window that asked for the update is still open and reloads itself when this copy answers }
  Started := True;
  if not Exec(ExpandConstant('{app}\venv\Scripts\pythonw.exe'), '"' + ExpandConstant('{app}\app\webui.py') + '" --restarted',
              ExpandConstant('{app}\app'), SW_SHOWNORMAL, ewNoWait, Code) then
    Log('Couldn''t start GoodGlass: ' + SysErrorMessage(Code));
end;

procedure DeinitializeSetup;
begin
  { stopped before the new code was in place: put the last version back, and start it if it was updating itself }
  if not Installing or Started then Exit;
  if not FileExists(ExpandConstant('{app}\app\webui.py')) then
    PutOldAppBack;
  if IsUpdating and FileExists(ExpandConstant('{app}\app\webui.py')) then StartApp;
end;

procedure WriteDataChoice;
var
  D, PointerFile: String;
  Lines: TArrayOfString;
begin
  D := DataChoice;
  if D = '' then Exit;
  PointerFile := ExpandConstant('{app}\data-location.txt');
  if CompareText(D, ExpandConstant('{app}\data')) = 0 then
    DeleteFile(PointerFile)
  else
  begin
    if not ForceDirectories(D) then
      Log('Couldn''t make the data folder ' + D);
    SetArrayLength(Lines, 1);
    Lines[0] := D;
    if SaveStringsToUTF8File(PointerFile, Lines, False) then
      Log('Data folder: ' + D)
    else
      Log('Couldn''t write ' + PointerFile);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Reason: AnsiString;
  Quiet: String;
begin
  if CurStep = ssPostInstall then
  begin
    WriteDataChoice;
    WizardForm.StatusLabel.Caption := 'Setting up Python and libraries (a few minutes the first time)...';
    Quiet := '';
    if WizardSilent then Quiet := ' -Quiet';  { no "Press Enter" at the end: nobody may be there }
    Log('Setting up the libraries: install-windows.ps1 (its own log: ' + ExpandConstant('{app}\setup-log.txt') + ')');
    if not Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\app\installer\windows\install-windows.ps1') +
                '" -AppHome "' + ExpandConstant('{app}') + '"' + Quiet, '', SW_SHOW, ewWaitUntilTerminated, Code) then
    begin
      Reason := 'PowerShell didn''t start: ' + SysErrorMessage(Code);
      Code := -1;
    end
    else if Code <> 0 then
    begin
      if not LoadStringFromFile(ExpandConstant('{app}\setup-failed.txt'), Reason) then
        Reason := 'it stopped with code ' + IntToStr(Code);
    end;
    if Code <> 0 then
    begin
      Log('Library setup failed: ' + Reason);
      PutOldAppBack;
      if not WizardSilent then
        MsgBox('GoodGlass couldn''t finish setting up: ' + Reason + #13#10#13#10 +
               'Details are in ' + ExpandConstant('{app}\setup-log.txt') + '. Fix that, then run the installer again from File Explorer.', mbError, MB_OK);
    end
    else
    begin
      Log('Library setup finished.');
      DelTree(ExpandConstant('{app}\app-old'), True, True, True);
    end;
    if IsUpdating then StartApp;
  end;
end;

procedure DeleteOwnData(D: String);
begin
  { only GoodGlass's own files (the same list as movedata.py): anything else in there stays, and so does the folder then }
  D := AddBackslash(D);
  DelTree(D + 'thumbs', True, True, True);
  DelTree(D + 'image-model', True, True, True);
  DelTree(D + 'out', True, True, True);
  DeleteFile(D + 'media-index.db');
  DeleteFile(D + 'media-index.db-wal');
  DeleteFile(D + 'media-index.db-shm');
  DeleteFile(D + 'media-index.db.copying');
  DeleteFile(D + 'locations.json');
  DeleteFile(D + 'shoots.json');
  DeleteFile(D + 'ignored.json');
  DeleteFile(D + 'videos.json');
  DeleteFile(D + 'webui-settings.json');
  DeleteFile(D + 'backup.json');
  DeleteFile(D + 'locations.tmp');
  DeleteFile(D + 'shoots.tmp');
  DeleteFile(D + 'ignored.tmp');
  DeleteFile(D + 'videos.tmp');
  DeleteFile(D + 'webui-settings.tmp');
  DeleteFile(D + 'backup.tmp');
  DeleteFile(D + 'index.lock');
  DeleteFile(D + 'moving.lock');
  DeleteFile(D + 'index-log.txt');
  DeleteFile(D + 'webui-log.txt');
  DeleteFile(D + 'mcp-service-log.txt');
  DeleteFile(D + 'mcp-service.pid');
  DeleteFile(D + 'migrate-result.json');
  DeleteFile(D + 'move-result.json');
  RemoveDir(RemoveBackslash(D));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  D, Why: String;
begin
  if CurUninstallStep = usUninstall then
    QuitRunningApp;
  { The data folder holds the index, thumbnails, settings and the image model. Keeping it is the default: reinstalling
    carries on where it left off. Photos and videos are never in it. }
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    D := DataFolder(ExpandConstant('{app}'));
    Why := DataDeleteProblem(D, ExpandConstant('{app}'));
    if DirExists(D) and (Why <> '') then
    begin
      Log('Kept the data folder ' + D + ': ' + Why);
      MsgBox('Your GoodGlass library folder was kept (' + D + '): ' + Why + '.' + #13#10#13#10 +
             'Delete it yourself if you''re sure.', mbInformation, MB_OK);
    end
    else if DirExists(D) then
      if MsgBox('Also delete your GoodGlass index?' + #13#10#13#10 +
                'It holds your index, thumbnails, stars, names and the image model (' + D + ').' + #13#10 +
                'Your photos and videos are not affected either way.' + #13#10#13#10 +
                'Yes: delete it.  No: keep it, so reinstalling carries on where you left off.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DeleteOwnData(D);
        DeleteFile(ExpandConstant('{app}\data-location.txt'));
        RemoveDir(ExpandConstant('{app}'));
      end;
  end;
end;
