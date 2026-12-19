-- "Uninstall GoodGlass.app": asks, then runs the installed copy's uninstall-mac.sh. Built by scripts/build_installer.py.
set theTitle to "Uninstall GoodGlass"
set appHome to POSIX path of (path to library folder from user domain) & "Application Support/GoodGlass"
set uninstaller to appHome & "/app/installer/mac/uninstall-mac.sh"
try
	do shell script "test -f " & quoted form of uninstaller
on error
	display dialog "GoodGlass isn't installed on this Mac (nothing in " & appHome & ")." buttons {"OK"} default button 1 with title theTitle
	return
end try
display dialog "Uninstall GoodGlass?" & return & return & "This removes the GoodGlass app, its start-at-login items, and its Python and libraries. Your photos and videos aren't touched." buttons {"Cancel", "Uninstall"} default button "Uninstall" cancel button "Cancel" with title theTitle with icon caution
set info to do shell script "bash " & quoted form of uninstaller & " --info"
set answer to button returned of (display dialog "Also delete your GoodGlass library?" & return & return & info & return & return & "It holds your index, previews, stars, names and the image model. Keep it, and reinstalling carries on where you left off." buttons {"Delete library", "Keep library"} default button "Keep library" with title theTitle with icon caution)
if answer is "Delete library" then
	set flag to " --delete-data"
else
	set flag to " --keep-data"
end if
set outcome to do shell script "bash " & quoted form of uninstaller & flag & " 2>&1 | tail -1"
display dialog outcome buttons {"OK"} default button 1 with title theTitle
