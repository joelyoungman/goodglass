---
description: North star for GoodGlass, the local photo and video app that culls shoots, searches a whole library and lets any AI use it, without touching the originals.
tags: [north-star, goodglass, culling, photo-library, mcp, local-first, installers]
---

# GoodGlass: What Great Looks Like

> Find the good shots, in one shoot or a whole lifetime of photos, and take better ones next time. On your own
> computer, with your originals left exactly as they were.

A photographer gets home from a wedding with 2,000 photos and a few video clips. She downloads GoodGlass, installs
it without opening a terminal, and points it at the shoot folder. A few minutes later the bursts are grouped, the
best of each moment is suggested, and the blurry and eyes-closed frames are flagged. She works through them with the
keyboard, plays the clips where they sit, and copies her picks to a Selects folder for editing. Nothing left her
computer, and not one original changed. Her friend has 30 years of family photos on two drives. He turns on the
library, and later asks his AI assistant to "find the photos of Mum at the beach in the nineties". The assistant
finds them through GoodGlass, without uploading a single photo.

---

## Installing and starting

- A person on Windows or macOS should be able to install GoodGlass from one download, with no terminal and no
  separate installs of Python, ffmpeg or AI models
- A first-time user should be able to cull their first shoot without reading any instructions
- A person who only culls shoots should be able to use GoodGlass without setting up a library
- A person should be able to update GoodGlass from inside the app
- A person should be able to uninstall GoodGlass and find every photo and video exactly as they left it
- A person updating from an older version should be able to keep their index, marks and names without indexing again

---

## Culling a shoot

- A photographer should be able to open any folder as a shoot, wherever it is on their computer or drives
- A photographer should be able to see bursts and look-alike shots grouped, with the suggested best of each group and
  the reasons it was chosen
- A photographer should be able to spot blurry, eyes-closed, badly exposed shots at a glance
- A photographer should be able to pick, reject, star and compare shots using only the keyboard
- A photographer should be able to see a suggested star rating for every shot and accept or override it
- A photographer should be able to play the shoot's video clips in place, whatever camera made them
- A photographer should be able to copy picks to a Selects folder and open them in their own editor, with RAW edits and
  stars carried along
- A photographer should be able to move rejects out of the way and put any of them back

---

## Made for photographers

- A photographer should be able to see aperture, shutter speed, ISO, focal length, camera and lens on any photo, and
  hide them with one key
- A photographer should be able to see where a shot is in focus, at a glance
- A photographer should be able to zoom to 100% on the part of the shot that matters, such as the eyes
- A photographer should be able to work with RAW and JPEG pairs as one shot, and see which files a shot has
- A photographer should be able to sort and filter by the settings they shot with, such as lens, focal length or ISO
- A photographer should be able to use the words and shortcuts they already know from Lightroom and Photo Mechanic

---

## Becoming a better photographer

- A photographer should be able to see, on their own photo, what made it work: the composition lines it hits (thirds,
  leading lines, symmetry, a level horizon) and what the light and focus did
- A photographer should be able to see how their settings shaped a shot, such as why the background blurred or the
  motion froze, in plain words
- A photographer should be able to compare two similar shots and see why one is suggested over the other
- A photographer should be able to get one short, specific tip from their own shoot, about something they can change
  next time
- A photographer should be able to accept a mission, such as "take a black and white photo that captures your mood
  today", and find the photos they took for it afterwards
- A photographer should be able to see how their shooting changes over months, such as sharper shots or more varied
  focal lengths
- A photographer should be able to turn tips and missions off entirely
- A photographer should be able to get all of this without any photo leaving their computer

---

## Searching a whole library

- A person should be able to find photos and videos by describing what is in them, in plain words
- A person should be able to narrow a search by date, camera, colour, folder and the people in the photo
- A person should be able to name a face once and then find that person across the whole library
- A person should be able to find exact copies, look-alikes, blurry photos and unreadable files across their drives
- A person should be able to play any video in their library inside the app, in any common camera format
- A person should be able to see whether the index is up to date and bring it up to date with one action
- A person should be able to keep using their computer normally while GoodGlass indexes

---

## Working with any AI

- A person should be able to connect any MCP-capable AI to their library by pasting one snippet
- A person should be able to switch to a different AI without re-indexing or losing anything
- A developer should be able to script against GoodGlass through a documented local API
- A developer or AI should be able to read the index file directly, using its published format
- An AI should be able to search a library of tens of thousands of photos without the photos or the index ever being
  uploaded

---

## Owning your photos and your data

- A person should be able to trust that GoodGlass changes a file only when they act on it, and that every such action
  can be undone
- A person should be able to use every feature with no internet connection once the models are downloaded
- A person should be able to index and search any number of photos with no AI account and no per-photo cost
- A working photographer or small business should be able to use GoodGlass for paid work at no cost
- A business should be able to use what GoodGlass finds in commercial work, because every model it ships allows that
- A person should be able to take their stars, picks, rejects and people's names with them, in formats other photo
  apps read
- A person should be able to stop using GoodGlass at any time without losing any of their work
- A person who finds GoodGlass useful should be able to chip in money in a few clicks, and never be asked twice

---

## What Great Looks Like

- Culling a shoot feels like flicking through prints on a light table: fast, by keyboard, and with the decisions
  already half made.
- People come back to GoodGlass after a shoot to see what they did well, not only to sort. Over a year, their keep
  rate goes up.
- A working photographer feels the app was made by one of them. The camera's details are there when they want them,
  and out of the way when they don't.
- People stop worrying about what the app might do to their photos. They trust it with the only copy.
- Everyone runs the same app, on Windows and Mac. A feature added for one person reaches the rest in the next update.
- The library stops being a pile of folders nobody can search. Asking an AI for a photo works the way asking a
  person who knew the albums would.
- A power user can see and script everything GoodGlass knows, and a casual user never has to know that's possible.
- Nobody pays for GoodGlass in photos, privacy or lock-in. The people who pay do so because they want to.

---

## We have failed if:

- the installer works on the build machines but a real person on a fresh Mac or PC gets stuck, and gives up
- the first screen asks a new user to understand libraries, indexes or MCP before they can cull one shoot
- the power-user features make the app harder to use for someone who only culls shoots
- the app is slow or heavy enough that people close it rather than leave it running
- a suggested best shot or star rating is wrong often enough that photographers stop looking at the suggestions
- Culling and the library drift apart into two apps, with each feature built twice
- the tip link feels like a paywall or a nag
- the feedback is so generic ("try the rule of thirds") that photographers learn nothing from it
- tips and missions feel like homework or a nag, and people turn them off in the first week
- the feedback marks a deliberate creative choice as a mistake, such as a centred subject or a dark, moody frame
