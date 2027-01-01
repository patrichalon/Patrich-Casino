# Patrich Casino

Patrich Casino is a desktop Texas Hold'em-inspired card game for private local networks. The room host runs the authoritative game server and plays through the same client interface as everyone else. No account, cloud service, external host, or third-party Python package is required.

## Run

1. Install Python 3.10 or newer with Tk support (Windows' standard Python installer includes Tkinter).
2. Run `py main.py` on Windows, or `python3 main.py` on macOS/Linux.
3. Choose **Create room**, set a room name, player limit, starting balance in ILS, and TCP port. The default balance is 1,000 ILS. The host joins as administrator automatically.
4. Other players can use **Rooms on your LAN** or enter the host's private IPv4 address and port. The default game port is `5050`.
5. The host starts a round once at least two players are connected.

Allow the app through the operating-system firewall on **Private networks**. TCP carries game traffic; UDP broadcast on port `50551` announces rooms for discovery. Discovery is best-effort and can be blocked by Wi-Fi client isolation, VLANs, or firewalls; manual private IPv4 entry remains available. The app does not attempt public-IP discovery or internet hosting.

## Architecture

- `lanpoker/server.py` owns each room, accepts concurrent TCP clients on a dedicated thread per connection, validates structured newline-delimited JSON messages, and broadcasts per-player state.
- `lanpoker/engine.py` is the authoritative room and round state machine. It controls player order, turns, cards, scoring, disconnections, and administrator actions.
- `lanpoker/cards.py` builds and shuffles the standard deck and evaluates the best five-card hand from each player's two private cards and the shared board.
- `lanpoker/client.py` handles TCP client sessions and listens for UDP room announcements.
- `lanpoker/ui.py` provides the Tkinter lobby, LAN browser, chat, and animated card-table view.

Each room is a separate host process and TCP port. A host-created random administrator key is used only for the host's local client connection; other clients cannot request administrator actions. The server creates a distinct state snapshot for each connection: it includes only that player's private cards, never opponents' private cards. Clients submit only a name and an allowed action; they cannot submit cards, hand rankings, or scores. A reconnect token is private to its player and permits reclaiming the same identity; if a player rejoins during a live hand, they are safely sat out until the next round rather than regaining dealt cards.

## Game rules

Each player starts with the balance configured by the room administrator (1,000 ILS by default). Each round takes a 1 ILS ante from every eligible player and deals two private cards. Betting proceeds in turn through pre-flop, flop, turn, and river. On their turn, a player can fold, check when no bet is owed, call the outstanding bet, or bet/raise to a valid ILS amount. The bet field is the player's total contribution for that street. Opening bets are at least 1 ILS; raises must increase the current bet by at least the previous full raise, except for a short all-in. Short stacks can call all-in; side pots are awarded only among eligible players. Betting ends when all remaining players have matched the bet or are all-in, after which the next community cards are revealed. If everyone but one player folds, that player wins without a showdown. Otherwise, the best five-card Hold'em hand wins at automatic showdown. Tied hands split each pot, with any indivisible ILS remainder assigned in seat order.

Players with no balance sit out subsequent rounds. They may re-enter between rounds with the room's configured starting balance. Player balances and current street bets are visible to everyone at the table; private cards are visible only to their owner.

## Test

Run the built-in standard-library tests with:

```powershell
py -m unittest discover -s tests -v
```

The tests cover hand ranking, round progression and scoring, private-card isolation, invalid actions, simultaneous rooms, and TCP client behavior on one computer. Testing across separate computers additionally requires two devices on the same LAN with firewall access enabled.
