This file comes with a working web front-end and blockchain agent, the same you'll use to pay tickets to booths in the final project. It is implemented in `bc_agent.py` and requires no coding from you. It will only work if your `blockchain.py` works.

To run the front-end, you need some user account information. For testing, we provide three user accounts, one each in `config/priv_user1.json`, `config/priv_user2.json`, and `config/priv_user3.json`. You can run the code as

    python3 bc_agent.py -v config/priv_user1.json

It will print the user accounts it knows about, then the usual aiohttp "Running on" message that shows the port you should conenct to, and then a warning message for each testing agent that is not already running. Those warnings can generally be ignored, unless it lists a port you thn kyou do have running in another terminal window.

You can then navigate to the running page (`http://localhost:34010`, `http://localhost:34011`, or `http://localhost:34012` depending on the config file used; replace `localhost` with yout VM name if you are running it on your VM) in a web browser, log in with one of the accounts printed out, and initiate balance transfer actions from there.

To get the most out of this, you proably want at least two running instances using different configs
and to log in to one using the player account (e.g. `user1`) and the other logged in with the booth account (e.g. `user2_b`). You can then see that tickets that one sends to the other influences both accounts.
