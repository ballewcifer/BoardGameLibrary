# Release Notes

## Desktop v8.0.0 - Friend groups

- **Group the friends you play with.** Name a group like "Tuesday crew" and add everyone in it to a play in one tap. Create and edit groups from the Friends tab.
- Removing a group never removes the friends in it. Groups are kept in backups, and your existing library is unchanged.
- **Phones:** the star and trash buttons on each friend are further apart.
- **Desktop:** the recap window is always wide enough for its buttons.

---

## Desktop v7.9.0 - Favorite friends

- **Star the friends you play with most.** They are listed in a Favorites section at the top of the Friends list, and come first when you pick players or choose who to lend a game to.
- Favorites are kept in backups. Your existing library is unchanged.
- **Leaderboard:** co-op "All" wins are no longer ranked as if "All" were a player; they are totalled separately.
- **Mac:** the gold, silver and bronze medals show their 1, 2 and 3 again.
- **Desktop tables:** Leaderboard and Stats now have column headings and more detail (plays, win %, last win, time played, top winner). Friends shows plays and last played, Lending shows days out, and the Play log gives players and scores more room.

---

## Desktop v7.8.0 - Lending tab, one set of Plays filters, easier-to-read tables

- **History is now Lending**, showing checkouts only. Its read-only Plays list is gone, because the Plays tab shows every play and can filter, edit and hide columns.
- **One Lending quick action** on the Dashboard replaces Check out and Check in. It asks which you want, or goes straight to the only one that makes sense.
- **Plays filters on one line.** The buttons for a play (Log, Edit, Duplicate, Delete) and the Play Log / Leaderboard / Stats switch are on the top row. One filter row (search, game, friend, when) is shared by the Play Log and Stats, and fits on one line on a maximized window. The Play Log can now be filtered by friend, search and time period, not just game.
- **Easier-to-read tables** everywhere (Games, Plays, Lending, Friends, the Dashboard and a friend's loan history). Text is left-aligned, every other row is lightly shaded in your theme's tint, rows are taller to suit your text size, and dates are never cut off.

---

## Desktop v7.7.0 - Hide table columns, tidier Plays buttons

- **Hide columns you don't need.** Right-click any column heading on the Games table, Plays, History or Friends and tick columns on or off. On Plays there's also a **Columns…** button. Your choice is remembered. The game or name column always stays.
- **Plays buttons on two rows**, so **Duplicate selected** and the rest are never cut off on a narrower window or at larger text sizes.
- **No accent stripe under the header**, for a cleaner top bar.
- **The self-hosted Web version is retired.** Desktop (Windows and macOS) and the phone app carry on. Your library is unaffected, because Web used the same library file as Desktop.

---

## Desktop and Web v7.6.0 - Compare side by side, Shelf view, quick check out and check in

Catches Desktop and Web up with the phone app (3.0.4).

- **Compare two collections side by side**: only in the first, in both, only in the second. Desktop: Library > Compare Collections Side by Side. Web: the **Side by side** button on the Games page.
- **Shelf view on Desktop**: covers only, with an amber strip under a game that's out and a red one when it's overdue. Pick it from **View**. (Web had it in 7.5.0.)
- **Check out and Check in quick actions** on the Dashboard. On Desktop they open a short searchable list of games; on the Web they go to your available games and to what's checked out.
- **Status is optional when you add a game**, as on the phone. A game with no status stays in your games list without being called Owned, Wishlist and so on.
- **Web: games no longer on BGG.** After a sync, the Dashboard lists games that are no longer in any synced BGG collection. Tick the ones to remove, or keep them all (you won't be asked about those again). Desktop already asked.
- **Desktop: clearer message after removing games.** If a game is also in another collection, it stays in your list and the app now says so, instead of reporting it as removed.
- **Web fix:** games you added by hand now open their details page (they showed "Not found").

Your data is unchanged by this version; nothing about how games, plays, loans or collections are stored changed.

---

## Desktop and Web v7.5.0 - Game Picker, owners, duplicate a play and more

Brings Desktop and Web in line with the phone app (3.0.x).

- **Game Picker.** The random picker is now the **Game Picker**: choose players, time, complexity, type, and whether it's a game you haven't played, then press Pick. After a pick the button reads **Pick again**. Expansions and promos are never picked.
- **BGG search results are grouped** into Main games, then Expansions, then Promos, with the closest name match first (Add Game, and the Log Play search for a game that isn't in your library).
- **Owned by.** With two or more collections loaded, a game's details (and its card on the Web) show who has it: the claimed owner's first name, otherwise the collection's name.
- **Duplicate a play** for a rematch: Desktop's Plays tab has **Duplicate selected**; the Web's play list has **Duplicate**. The copy has the same game, players, winner, length, scores and notes, dated today.
- **Dashboard quick actions** on Desktop and Web: Log a play, Game Picker, Add a game, Add a friend (and Recap on Desktop once you have plays).
- **Shelf view** on the Web: a covers-only view of your games, remembered between visits.
- **Clearer colors.** The Ocean, Teal, Forest and Bronze themes were darkened so white text on their buttons passes the 4.5:1 contrast standard (all 12 desktop themes now do).

Not in this release: Desktop Shelf view, and the phone app's side-by-side collection compare (the existing shared / unique / A-not-B filters are unchanged). Your data is unchanged by this version; nothing about how plays, loans or collections are stored changed.

---

## Desktop v7.4.2 - Small fixes

- After logging a play from a game's details window, the window refreshes right away.
- Importing a backup (for example from the phone app) now downloads cover images for the new games in the background.
- The **Type** filter (such as Cooperative) now shows as an applied filter you can remove.
- In the recap's number details, the window sizes itself to fit the whole list.

---

## Desktop v7.4.1 - Click a recap number to see what it means

- In the **Share recap...** preview, click any number tile for a plain-English definition and the lists behind it: **Players** shows each person with their play count, **Games** lists every game played, **New** lists the games first played that period, and **H-index** explains the measure (the most games you played at least that many times each) and shows the games that make up yours. The saved picture is unchanged.

---

## Desktop v7.4.0 - Share a recap card, and a safety copy before upgrades

- **Share a recap card.** On the Plays tab, Stats has a **Share recap...** button. Pick a month or a year and it draws a picture of your plays: totals (plays, games, players, new games, H-index, and hours), your most played games as cover art with a play count on each, plays per day or per month, and your top categories. Save it as a PNG to post or send. Cover art is shown whole, and the picture carries the "Powered by BGG" logo and a credit to BoardGameGeek, which BGG's terms require on anything shared publicly.
- Tiles with no data are left out instead of shown empty. **Hours** only appears when at least half of that period's plays have a duration, since a total from a few logged plays would badly undercount.
- **A safety copy before upgrades.** The first time a new version starts, it saves a copy of your library to a `backups` folder next to your data (the newest five are kept) before touching anything. Nothing in this release changes how plays, loans, friends or collections are stored, and an automated test upgrades an older-style library and checks every value is unchanged.

---

## Desktop v7.3.0 - Play stats

- **New Stats view on the Plays tab:** your most played games (all time, this year, or the last 30 days; click a game to see its plays), each player's win rate, and plays by month for the last year.
- **Search and filters on Stats:** search by game or player, filter by game and friend, and see how many plays match.
- **Medals:** first, second and third place now get gold, silver and bronze medals on the Leaderboard, Dashboard and Stats.
- **Fixed:** syncing a BoardGameGeek username with different capitalization no longer creates a second copy of the same collection. Collections that were already duplicated stay as they are until you clear one.

---

## Play history for a game (Mobile v2.8.2, Desktop and Web v7.1.2)

- **See when and how often you played a game.** Pick a game in the Plays filter and a summary line appears: "Played 6 times", the date last played and the date first played, or "Not played yet". The play log below is filtered to that game as before. Any game in your library can be picked, including ones with no plays.
- **Game details** now show the same at a glance: on desktop a "Played N times · last <date>" line under the title, and on the web a "Plays" card with the count, last played date, and up to 10 recent plays with the winner ("and N earlier" if there are more).
- The summary updates when you log, edit or delete a play. On the web it is real text that screen readers announce.

---

## Desktop/Web v7.1.1 - "In Collection" fix

- **Games with no status checked on BoardGameGeek are no longer imported as Owned.** BGG keeps a game in your collection (shown as "In Collection") when you only rated, commented on or played it, even if none of Own, Wishlist, etc. is ticked. Those games used to show up as Owned and could be checked out. They now import with an "In Collection" label and a neutral grey badge, are not loanable, and can be filtered and edited like any other status. Set a real status on the game if you do own it.
- **Duplicate rows merged.** If BGG lists the same game more than once in your collection, the statuses are now combined (Owned still wins) instead of the last row winning.
- **To correct games already in your library, run a sync again.** A status you changed by hand in the app is left alone.

---

## Desktop/Web v7.1.0 - "Not played yet"

- **Mark games you own but haven't played.** It is your call, not automatic: a game with no plays in the app may still have been played before you started using it. Mark a game "Not played yet" and it stays marked until you log a play for it, which clears the mark for you.
- **Desktop**: a "Not played yet" checkbox in the game's details window (shown only for owned games with no plays), plus right-click items to mark or clear one game, or several selected rows at once. Games that can't be marked (already played, or not owned) are skipped and you are told how many. The Games table has a new sortable "Unplayed" column, cards show an "UNPLAYED" tag on the cover, and the details window shows a "Not played yet - Log a play to clear" banner.
- **Web**: the same checkbox in Edit Game, an "Unplayed" / "Played" button in Select mode (it flips to "Played" when every selected game is already marked), an "UNPLAYED" corner ribbon on game cards, and the banner on the game page. The colour follows your chosen theme, and the text stays readable in all of them.
- **Filter and Surprise Me**: a "Not played yet" filter on the Games screen, and an "Only games I haven't played" option on the random game picker (off by default), on both desktop and web.
- **Backups** carry the mark, and older backups without it still restore. A restored mark is dropped for any game that has plays, so it can never contradict your play log.

---


Covers Desktop/Web **v6.9.0 → v6.9.5** and Mobile **v2.2.8 → v2.5.4** (2026-08-04 to 2026-08-24).

This file is duplicated in the companion [BoardGameLibrary](https://github.com/ballewcifer/BoardGameLibrary) repo (Desktop/Web) since most of this window's work spanned all three platforms.

---

## Onboarding & getting started (Mobile)

- Added a first-launch splash screen explaining what the app does and how to get started — shown once. (v2.5.0)
- The Dashboard now shows a "Let's build your library" prompt when your library is empty, instead of a blank page with no next step. Tapping it offers a choice of syncing BoardGameGeek, scanning a barcode, or adding a game manually. (v2.5.0)
- BoardGameGeek sync now runs automatically once every 24 hours in the background when a username is configured, instead of requiring a manual tap every launch. (v2.5.0)

## Adding games

- **Mobile**: added barcode scanning as a third way to add a game — scan a box's barcode, and the app looks it up and searches BoardGameGeek for a match to confirm. (v2.5.0)
- **Mobile**: added a persistent "+" button to add a game on the Games tab (previously only reachable via the "⋯" menu); later changed from a floating button to a header icon button matching the same style already used on the Plays tab. (v2.3.3, v2.5.4)
- **Desktop**: added a persistent "+ Add Game" toolbar button (previously menu-only via Library → Add Game…). (v6.9.2)

## "Members" renamed to "Friends"

Renamed throughout all three platforms' UI — tab labels, buttons, alerts, empty states, table headers — since testers found "Members" confusing for what's really "who you lend games to." Internal code and database field names are unchanged. (v2.5.0, v6.9.4)

## Crash & error reporting (Mobile)

Added Sentry crash/error reporting after a TestFlight tester hit an unrecoverable first-launch crash with no diagnostic information available. Now paired with a proper error-boundary fallback screen. Disclosed in the app's privacy policy and store listings. (v2.3.1)

## Dashboard cleanup

Recent Plays and Most Played were each a single cramped line mixing date/name/winner or rank/name/count. Recent Plays now shows the game name on its own line with date and winner below; Most Played gets an aligned rank column matching Top Winners' row style. (v2.5.2, v6.9.5)

## Bug fixes

- **Mobile**: fixed a first-launch crash race where a screen could query the database before its tables were created, on a small percentage of fresh installs. (v2.3.2)
- **Mobile**: fixed BoardGameGeek sync reporting more games "synced" than actually appeared in the library — caused by BGG occasionally listing the same game twice in a collection, which correctly collapses to one row but was inflating the reported count. Also fixed on Desktop/Web (shared sync code). (v2.3.3, v6.9.1)
- **Mobile**: fixed a visible screen flicker on Android when opening Add Game (or several other actions) from the "⋯" menu — two native modal windows briefly overlapped. (v2.3.3)
- **Mobile**: fixed the "⋯" menu on the Games tab being able to grow taller than the screen on smaller devices or with larger text sizes, cutting off the last item ("Clear Collections…") with no way to scroll to it. (v2.5.3)
- **Mobile**: fixed a gap where a library with only one collection had no way to clear/reset it. (v2.5.1)
- **All platforms**: game titles now alphabetize the way BoardGameGeek does — ignoring a leading "The", "A", or "An" (e.g. "The Castles of Burgundy" sorts under "C"). (v2.5.0, v6.9.4)

## UI polish

- **Mobile**: the Games grid now adds columns on wider screens (tablets, landscape, unfolded foldables) instead of stretching each card wider — BGG's low-resolution thumbnails were visibly blocky when stretched on larger screens. (v2.3.4)
- **Mobile**: minor icon and floating-button sizing consistency fixes, and Friends-related copy cleanup. (v2.5.1)

## Store distribution (Mobile)

Automated App Store Connect and Google Play submissions end-to-end — `eas submit` now runs non-interactively for both platforms using stored API credentials, so a tagged release can go from build to TestFlight/Play Console without manual uploads.
