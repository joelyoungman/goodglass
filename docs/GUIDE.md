# Using GoodGlass

How each part works. New here? Start with the [README](../README.md): install it, choose a shoot folder, and press ? in
Cull for the keys.

The tabs along the top are **Search**, **Cull**, **People** and **Tidy up** (Duplicates, Blurry and Unreadable, switched
with the buttons under it). The gear (**⚙**) menu at the top right holds Import from card, Folders, Settings, _review, Ignored,
the version and Quit. The version line checks for a newer version; when there is one, an **Update** button shows next to
the ⚙. **Quit** stops the app (not during an index run: quit when it's finished). Hover over (or tab to) any button for
a short note on what it does.

The **activity meter** (four small bars left of the index badge) shows how busy the computer is: processor, graphics
card (an NVIDIA card on Windows), disk and network. Click it for the numbers. While GoodGlass itself is working (indexing,
reading a shoot, copying from a card) it says what, with a pulsing dot. GoodGlass only goes online to check for updates
and fetch its AI models, so other network traffic is other apps.

**Import from a camera card**: put the card in a reader and GoodGlass offers to copy its new folders (Settings can turn
the offer off; it's also in the ⚙ menu, and an **Import** button shows while a card is in). The folders keep the
camera's names (a Sony's 10061204 is the 4 December folder) unless you rename them, or press **Name by date** for
2026-12-04 style names. They go into the folder you choose the first time (Change… picks another, and it's
remembered). It only copies: nothing on the card is changed or deleted, a file already copied is skipped, and a folder
copied before counts as copied even after you renamed it. When the copy is done, **Cull** opens the newest folder. A
camera plugged in by USB often doesn't show as a drive: use a card reader, or the camera's Mass Storage USB mode.

**Settings** has two switches, both off for a new install:
- **Photo library**: the Search, People and Tidy up tabs, Folders, _review and Ignored in ⚙, the
  folder box and the index badge. Off, GoodGlass is just for culling: it opens on "Which shoot are we culling?" and has just
  Cull and Settings (and loads no search model at start-up).
- **MCP server for AI apps**: see [Using it with AI apps](#using-it-with-ai-apps).

Settings also shows where the index is, links to the API and index docs, and exports your marks.

**Search** opens with example searches to click. Tick boxes show when you hover a photo (or once anything is ticked),
and the bar along the bottom with what you can do to them appears once something is. In **Cull**, **Pick**, **Reject** and the stars under the
photo do what P, X and 1–5 do, and light up to show the photo's marks.

**Settings on photo** (I, in Cull and in a photo's preview, as Lightroom's info overlay) shows the shutter speed,
aperture, ISO, focal length and camera in a small see-through label in the photo's bottom-right corner, so they're in
front of you while you review, and in any screenshot you share. It's on by default. In Cull, I cycles off, settings,
settings and the Why? card; in the preview it turns them on and off. Ctrl I or the button shows or hides them, and
the choice is remembered.

**Tips** help you become a better photographer from your own photos. They say what a photo does, never that a choice
was wrong, and leave out anything that can't be measured well. All of it is worked out on this computer.
- **What made it work** (Ctrl Alt O, Lightroom's loupe overlay key, or the button in Cull and the preview) draws the
  composition a photo hits on it: the subject on a thirds point (or centred), a long line across the frame that's
  level or sits on a thirds line, left-to-right symmetry, and lines that lead the eye to the subject or into the frame.
  When none stands out it says so, since plenty of good photos follow no guide.
- **Your settings, explained**: under the camera settings (I), a line each on what the aperture, shutter speed, ISO
  and focal length did, such as "1/2000s: fast enough to freeze fast motion". Aperture and focal length are judged
  for the camera's own sensor (its 35 mm equivalent), so f/1.7 on a phone isn't called a blurred background; a camera
  that doesn't record its sensor size gets no line for those two.
- **Why this one**: in Compare, under each photo of the moment, its score and where the frames really differ (focus,
  eyes, smiles, exposure), beside the suggested one.
- **One tip per shoot**: a line above the Cull view with one thing to change next time, drawn from the shoot itself,
  such as "12 shots at 1/30s came out soft; use 1/125s or faster at this zoom". It comes from three rules, and the
  one that fits the most shots wins: soft shots whose shutter was too slow to hand-hold at that focal length or to
  freeze people (the same rule and advice as the Why? card), faces out of focus at f/2.8 or wider on a camera (not a
  phone), and eyes closed. It needs at least 3 shots with the problem. Exposure and shutters slower than 1/8s never
  make a tip, since a dark frame or a blurred waterfall is often the point, and shots you
  picked are left out. × hides it for that shoot; a shoot with nothing to say shows nothing.
- Settings → **Tips** turns all four off.

**Renamed files** ("kiss.jpg", "birthday 012.jpg", not IMG_1234 or PXL_2025...) are usually your own edits of a
favourite, so Duplicates keeps them: exact copies keep a renamed copy over a camera-named one, and copies and bursts
keep every differently-named renamed file as well as the usual keeper. They're marked "renamed by you".

**The RAW behind an edit is never removed**: a renamed or edited photo (DSC01843-Enhanced-NR, IMG_1234-Edit) is
matched to the RAW it came from (taken within 2 seconds, edits keep the capture time; the most alike frame of a
burst). That RAW, and its JPEG, are kept in Duplicates, marked "RAW of portrait.jpg: kept", and Recycle Bin, Move to
_review and Cull's Deletes all refuse it, wherever the edit lives. Groups where everything is kept aren't shown.

**RAW + JPEG** of one shot (same folder, same name) show as one card ("JPG + ORF") everywhere; ticking it ticks both.

**Ignore**: "Ignore set" on a duplicate group, or "Ignore this folder" (in the **More** menu of a photo's preview, or next to a chosen
folder), leaves them out of Duplicates, Blurry and Unreadable, here and over MCP, until you undo it in **Ignored** (in
the ⚙ menu). Search still finds them. A set that gains a new look-alike comes back. **"Ignore duplicates in <folder>"**
on a duplicate group is for a folder of look-alikes kept on purpose: groups that are all inside it stop showing in
Duplicates, but a copy elsewhere still shows, and Blurry and Unreadable still look there.

- **Search**: describe a photo, click a thumbnail for a large preview, then "More like this". Videos come up too
  (or pick Photos only / Videos only next to the box), shown at their best-matching frame with ▶ and their length.
  The preview plays MP4, MOV and WebM (served with Range support, so seeking works); MTS, AVI and the like, or a
  codec the browser lacks, show their indexed frames instead, and Show in Explorer opens the file in Windows.
- **Folders** (in ⚙): the indexed folders and drives, with photo and video counts, whether each is connected and whether
  it's in a Google Drive mirror. **Add location…** (the folder picker), **Index now**, **Remove…**.
- **Duplicates**: exact, resized/re-saved copies, or bursts. Each exact/copies group pre-picks the copy to keep
  (highest resolution, then sharpest, then RAW over JPEG) and ticks the rest. Check bursts by eye: they are different shots.
  Look-alike groups gather around that kept photo (no chaining). Camera-numbered files with different numbers
  are never copies, and a burst spans at most 10 frames.
  In bursts, **★ best shot** marks the suggested pick with its reasons ("sharpest faces, everyone's eyes open, 2 of 3
  smiling, well exposed"), scored on face sharpness (or the whole frame), eyes open, smiles,
  nobody missing, exposure. A burst keeps that shot and its RAW/JPEG twin and ticks the rest. Shots in copies
  and bursts are flagged **blurry**, **faces out of focus**, **eyes closed** (sunglasses can read as closed),
  **too dark**, **too bright** or **blown highlights**.
  **Videos** are found straight from the folders: copies are the same size and bytes (first and last MB
  compared), or the same name (ignoring "- Copy", "(2)") with the same length (within half a second) and frames a
  quarter and three quarters in that look alike. Name and length alone aren't enough: camera names like 00009.MTS
  repeat on every card. A group keeps a name you gave it, then the biggest frame, the biggest file, the plainest name.
  Needs ffmpeg (the installer fetches it) for lengths and previews (without them only same-size copies are found); each video
  is measured once and remembered in videos.json, so the first look takes a minute.
- **Blurry**: worst first. Sharpness is the sharpest square of a 4x4 grid, and photos with an in-focus face are
  left out, so a sharp subject on a soft background isn't called blurry. Fog, open water and night skies score low too. Blurry photos with a clearly sharper shot of
  the same moment (burst look-alike, at least twice as sharp) are shown side by side with it, and "Tick these" ticks
  just those blurry ones; the rest may be the only photo of that moment. Recycling a blurry one is refused if its
  sharper shot is gone or going too.
- **Unreadable**: files that couldn't be decoded, with the reason.
- **People**: face groups, biggest first. Type a name and Save (click any face that isn't them first to leave it
  out). Named people then appear at the top; click one for all their photos. "Likely" photos have an unnamed face that closely matches that person's named faces (or sits in a group
  that is mostly them); naming more faces of someone finds more of their photos. Names stick when faces are regrouped.
  Each group offers up to three suggested names: people you've named whose faces look like the group, then
  words from its file and folder names that don't turn up across lots of other groups. Click one to fill the box.
- **_review**: files you parked, with "Restore to original folder".
- **Search** has **Shot with**: lens, ISO, focal length, aperture and shutter ranges, and a sort by any of them (or
  by date). Results then show each photo's lens and settings. The index reads the lens from the camera's maker notes
  when EXIF doesn't name it (older Canon DSLRs); photos indexed before that get it in the next index run, once each,
  at the same low priority as the other steps.
- **Cull**: the review page for one shoot. Any folder can be culled: **Choose shoot folder…** (the folder picker), paste a path on the start screen, or a
  recent shoot. A folder outside every location is remembered in `shoots.json` and just that folder is indexed, in the
  background: the shoot opens at once and fills in as its photos are read, with the step and progress at the top
  (reading photos, exposure, faces, focus, eyes and smiles, videos). Opening it again, or **Check for new photos**,
  reads anything new. A folder inside a location reads the library's index; new photos there are counted at the top
  with **Index them now**. A RAW and its JPEG twin are one photo. Photos are grouped per camera (bursts a second apart, or
  look-alikes within 45 seconds) and each group's suggested best is marked ★ with its reasons. Every photo gets a
  **Sharpness 0–100** compared with the rest of the shoot (on the faces for photos of people) and flags for
  blurry, eyes closed and exposure. Every photo also gets **suggested stars** (dim until you rate it) from focus,
  eyes open, smiles, exposure, contrast, colour, framing (rule of thirds) and a level horizon, weighted by the kind
  of shoot (asked the first time a shoot is opened; the menu beside the shoot's name changes it). Stars are shared out across the shoot
  (about the top 10% get 5), capped by problems; only a moment's best frame keeps the top stars. Colour and framing
  are measured in the background from the large previews the first time a shoot is opened (kept in `cull_looks`).
  **Videos** in the shoot are in it too, where they were filmed (by their recorded date, else the file's time), each
  on its own, with ▶ and their length: hovering one plays it muted (or flips through its frames), and the viewer plays
  it (muted to start), converting one the browser can't play first, with a progress bar, as the preview does. P, X,
  stars, Selects and Deletes work on videos as on photos; O plays it in the computer's own player.
  Shift I shows the Why? card; A accepts (pick with the suggested stars, next group). The side panel has **Show**: all photos, the
  best of each moment, person (named people, else the face groups), group of people, or kind of shot; **Sort**: as
  taken, sharpest or best first; **Filter** (not decided, picks, rejects, 3★ and up, suggested 4★ / 5★, smiling,
  problems, eyes closed, blurry), the groups as thumbnails. **Open in …** (Ctrl E) opens the photo in Photoshop or the
  editor chosen with ▾ (Lightroom Classic, Affinity, Capture One, darktable, GIMP or any app; kept in
  `webui-settings.json`); **Show file** (Ctrl R) shows it in Explorer. The viewer has **Open in …** too (the RAW twin
  when there is one).
  Keys are Lightroom Classic's wherever GoodGlass has the same thing: ← → photo, ↑ ↓ group (lands on the suggested
  best), P pick, X reject, U unflag, 1–5 / 0 stars, ] [ one star more / less, Ctrl ↑ ↓ flag up / down, Shift + P X U
  0–5 marks and moves on, C compare the group, G grid, E or Enter back to the single photo (Loupe), Z or click zoom to
  100%, F full-screen preview, I cycles the info on the photo (camera settings, then the Why? card too), Ctrl I shows
  or hides the settings, O faces (like Lightroom's People view; red = eyes closed), S best of each moment (like
  Lightroom's stacks), Ctrl E open in the editor (the Selects copy once there; RAWs in Camera Raw), Ctrl R show in
  Explorer, Ctrl Alt O what made it work (Lightroom's loupe overlay). GoodGlass's own: H highlights the parts in focus
  (green glow; also on hovering Sharpness), A accept,
  Shift I the Why? card, ? the list. From Photo Mechanic: T toggles the pick, + / = picks and − takes the pick off,
  Alt + 0–5 sets stars. Click, Ctrl-click, Shift-click, Shift ← → and Ctrl-A select several; P X U and stars mark
  them all. Marks are kept in `media-index.db`.

  **RAW + JPEG pairs** are one shot with a **RAW+JPG** tag (in Cull and in the library's grid); the **Files** chips under
  the photo (and in the library's preview) show each file of the shot, the RAW's own preview included.
  **Shot with** (side panel) narrows the shoot to one camera, lens, focal length, aperture, shutter speed or ISO, from
  the values in that shoot; the order menu sorts by any of them too.
  **Copy picks to Selects…** lists the files first, then copies them into `<shoot>\Selects` (never overwriting a
  photo; a RAW's `.xmp` edits come along and are refreshed if the original's is newer; RAWs without one get an
  `.xmp` with their stars). **Open Selects folder** and **Picks in Photoshop** are under **More**. **Move rejects to Deletes…** lists, then
  moves the X'd photos (RAW, JPEG and edits) into `<shoot>\Deletes`; Undo or **Put back from Deletes** moves them
  back. The index follows the files, and shoots leave out their Deletes folder. **Exclude a person…**: click a face
  of someone who asked not to be in the photos; every photo they seem to be in is listed to check, then marked X
  with a badge, and photos indexed into the shoot later are checked too. Selects folders are never indexed.
  ⚠ In a folder that Google Drive syncs, Selects copies upload and Deletes moves sync too. Culling never recycles
  anything; the action bar and the Delete key are off there.

The header badge says whether the index is up to date (new, changed or vanished files on disk, photos still
waiting for date/colours/faces, faces not yet grouped); **Update index** next to it runs the indexer in the
background (low priority, no window) and shows its progress. Only one index run can go at a time, from the
button or the command line (`index.lock`). Ticking: click a
checkbox or a caption; shift-click ticks or unticks everything since the last one. Duplicate groups have
"Tick others" and "Untick". The bar shows how much space the ticked photos take.

The Delete key sends the ticked photos to the Recycle Bin (or, in the large preview, the photo shown), after the
usual confirmation.

**Search** also knows the names you've given faces: `sam` opens that person's page, `sam at the beach` searches
only their photos; a link offers the plain word search instead. On a person's page, photos whose named face looks
more like someone else come first with a **check** badge (tick them and press "Not ...").

**Only in folder**: type a folder inside Pictures (`Sports/Soccer`) or a full path
and press Enter, or press the folder button to pick it in the folder picker; subfolders are included. While a folder is set the box is highlighted, the status line says so,
and the **×** in it clears it. In the large preview, **More**, then **Only this folder** fills it in for that photo.
Works in Search, Duplicates, Blurry and Unreadable, and as `folder` in the AI tools.

Actions on the ticked photos: send to the Windows Recycle Bin, move to `_review\<same subfolder>` in that photo location
(and back), copy to an export folder (default `Downloads\GoodGlass export`), or copy the paths.
Nothing is hard-deleted, and the database is updated after a move or recycle so the views stay correct.

⚠ In a Google Drive mirror, sending files to the Recycle Bin also removes them from Drive (recoverable from Drive's
trash for 30 days). Moving to `_review` keeps them in Drive. GoodGlass warns you in those folders.

Thumbnails are made on the fly and cached in the data folder's `thumbs/`. Links like
`http://localhost:8000/?q=red+car`, `?view=dupes&kind=copies`, `?view=blurry`, `?view=people`, `?view=person&name=...`
and `?folder=...` open a view directly. The large preview shows date, camera, lens, exposure, colours, people and a map link.
Set `MEDIA_INDEX_PORT` to run a second copy on another port.

## Videos, locations and indexing

Update index only reads new or changed files. Stop it any time: the next run carries on. It runs at low priority, so
the computer stays usable.

**Videos** are searchable: each gets about one frame every 10 seconds (at most 12), read the same way as a photo. A
search ranks a video by its best-matching frame and says where it is. Faces in videos aren't read.

**Folders** (in the ⚙ menu) are the folders and drives that are indexed. One that isn't connected (an unplugged drive) is skipped and
its photos stay in the index; removing a location forgets what GoodGlass knew about its photos (after asking) and
never touches its files. The first location is the main one. Each location has its own `_review` folder.

## Where your data is

The database, thumbnails, settings and image model live in one data folder, which Settings shows. **Settings > Move
data** moves it to another folder or drive: GoodGlass closes, copies it, checks the copy, switches to it and opens
again; the old copy stays until you remove it there. Don't use a network drive or a cloud-synced folder, which can
damage the database. Installing and updating never touch it.

After each index run that changed something, a copy of the index goes into `photoindex` in your main photo folder, so
it's backed up with your photos.

**Export** (in Settings) writes your stars, picks and rejects, and the names of the people in each photo, to one CSV and
one JSON file, or to XMP sidecars next to the photos that Lightroom, darktable, digiKam and others read. Sidecars are
only created or added to: GoodGlass never changes what another app already wrote.

## Using it with AI apps

Switch on **MCP server for AI apps** in Settings. It shows what to paste into Claude Code, Claude Desktop, Cursor, LM
Studio, or any other MCP app. The tools search and look things up; they can't change, move or delete a photo. The
service answers on this computer only, loads the search model on the first search (that one is slow) and lets go of it
after 30 idle minutes.

Scripts can use the same features over the [local API](API.md), and anything that reads SQLite can read the
[index](INDEX-FORMAT.md).

## Uninstalling

Windows: Settings > Apps > GoodGlass > Uninstall. Mac: double-click **Uninstall GoodGlass** (in the folder the download
unzipped to), or in Terminal `bash ~/Library/Application\ Support/GoodGlass/app/installer/mac/uninstall-mac.sh`.

Both ask whether to delete your library too (default: keep it, and a reinstall carries on where you left off). Your
photos and videos stay exactly as they are, and so does anything you made beside them: `Selects`, `Deletes` and
`_review` folders, `photoindex`, XMP sidecars and exports.
