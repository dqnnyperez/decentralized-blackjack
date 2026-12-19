import typing
import json
import hashlib
from dataclasses import dataclass

ROOT_HASH = 30791614295234051711832508548800469788824342480481074093233550318061354680202

# For convenience in typing, we define several type aliases
type Sender = typing.Callable[[dict],typing.Awaitable[None]]

class Change(typing.TypedDict):
    old: int
    src: str
    dst: str
    n: int
    memo: str

class Block(typing.TypedDict):
    change: Change
    signature: int

class UserData(typing.TypedDict, total=False):
    key: int
    host: str


@dataclass
class _BlockState:
    """Internal bookkeeping for a single block's derived state."""
    height: int
    balances: dict[str, int]
    paid: dict[tuple[str, str], bool]


class BlockChain:
    def __init__(self):
        """Initialize a blockchain with no blocks in it."""
        self._users: dict[str, UserData] = {}
        self._blocks: dict[int, Block] = {}
        self._states: dict[int, _BlockState] = {
            ROOT_HASH: _BlockState(height=0, balances={}, paid={})
        }
        self._parents: dict[int, int] = {}
        self._head_hash: int = ROOT_HASH
        self._pending_blocks: dict[int, Block] = {}
        self._waiting_children: dict[int, list[int]] = {}

    def add_users(self, userdata: dict[str,UserData]) -> None:
        """Add users to the set known by the BlockChain.
        userdata will be a dict with the following properties:
        
        - keys are user account names
        - values are dicts which may have several keys, including
            - "key": a large int which is this agent's public key
        """
        self._users.update(userdata)

    def create_block(self, src:str, dst:str, n:int, memo:str, privkey:int) -> Block|str:
        """Create a block that would apply the given delta to the current head;
        if this cannot be done for some reason, return that reason as a string.
        Include the following strings:
        
        - 'Unknown user: «username»' if the src or dst not previously added as a user
        - 'Not authorized' if this is not a booth-to-player or player-to-booth transfer
        - 'Not authorized' if this is is a self-transfer
        - 'Invalid amount' if n is not a permitted integer
        - 'Not paid` if src is a booth and the player isn't in a paid state
        - 'Wrong key' if the privkey does not match the pubkey of the src account
        
        If multiple messages might be returned, any one of them may be returned.
        """
        change: Change = {
            'old': self._head_hash,
            'src': src,
            'dst': dst,
            'n': n,
            'memo': memo,
        }
        error, player, booth, src_is_booth = self._analyze_change(change)
        if error:
            return error
        parent_state = self._states[self._head_hash]
        if src_is_booth and not parent_state.paid.get((player, booth), False):
            return 'Not paid'
        pub_entry = self._users.get(src)
        if pub_entry is None or 'key' not in pub_entry:
            return 'Wrong key'
        pubkey = pub_entry['key']
        change_hash = self._hash_change(change)
        signature = pow(change_hash, privkey, pubkey)
        if change_hash != pow(signature, 0x10001, pubkey):
            return 'Wrong key'
        return {'change': change, 'signature': signature}
        
    async def add_block(self, block: Block, send_json: Sender) -> None:
        """Add a block to the blockchain if it is valid.
        If it is invalid, ignore it.
        If it depends on a missing old value, request that through passed-in `send_json`
        and keep track of the unfinished block.
        
        If there are unfinished blocks that can be finished after adding this one,
        also add (or unverify and discard) those.
        """
        await self._process_block(block, send_json)

    def get_head_hash(self) -> int:
        """Returns the hash of the current head of the blockchain"""
        return self._head_hash

    def get_accounts(self) -> dict[str,int]:
        """Return the ticket count of each user in the current head of the blockchain.
        If the count of a "user" is 20 (the starting amount), the function can either 
        include "user":20 or omit the "user" entry entirely (which one is implementation defined).
        """
        return dict(self._states[self._head_hash].balances)

    def get_chain(self) -> dict[int, Block]:
        """Return all the blocks that have been added to this blockchain.
        Returns a dict where keys are the hash of each block's change
        and values are block objects.
        """
        return dict(self._blocks)

    def get_block(self, blockid: int) -> Block|None:
        """Given the hash of the change of a block,
        return that block if it is present in the BlockChain.
        Should be equivalent to self.get_chain().get(blockid),
        but ideally faster and/or a smaller return value.
        """
        return self._blocks.get(blockid)

    def is_live(self, blockid: int) -> bool:
        """Given the hash of a block's change,
        return True iff the block is on the path from the head to the root.
        We recommend optimizing for the case where the chain has millions of blocks,
        the block *is* on that path, and the block is close to the head."""
        if blockid == ROOT_HASH:
            return True
        if blockid not in self._blocks:
            return False
        target_state = self._states.get(blockid)
        head_state = self._states.get(self._head_hash)
        if target_state is None or head_state is None:
            return False
        if target_state.height > head_state.height:
            return False
        cursor = self._head_hash
        cursor_height = head_state.height
        while cursor_height > target_state.height and cursor != ROOT_HASH:
            cursor = self._parents.get(cursor, ROOT_HASH)
            cursor_height -= 1
        while cursor_height >= target_state.height:
            if cursor == blockid:
                return True
            if cursor == ROOT_HASH:
                break
            cursor = self._parents.get(cursor, ROOT_HASH)
            cursor_height -= 1
        return False

    async def _process_block(self, block: Block, send_json: Sender) -> None:
        change_hash = self._hash_change(block['change'])
        status = self._validate_and_store(block)
        if status == 'missing':
            parent = block['change']['old']
            if change_hash not in self._pending_blocks:
                self._pending_blocks[change_hash] = self._copy_block(block)
                self._waiting_children.setdefault(parent, []).append(change_hash)
                await send_json({'missing': parent})
            return
        if status == 'added':
            await self._process_ready_children(change_hash, send_json)

    async def _process_ready_children(self, start_hash: int, send_json: Sender) -> None:
        queue = [start_hash]
        while queue:
            current = queue.pop()
            for child_hash in self._waiting_children.pop(current, []):
                pending_block = self._pending_blocks.pop(child_hash, None)
                if pending_block is None:
                    continue
                status = self._validate_and_store(pending_block)
                if status == 'missing':
                    parent = pending_block['change']['old']
                    self._pending_blocks[child_hash] = pending_block
                    self._waiting_children.setdefault(parent, []).append(child_hash)
                    await send_json({'missing': parent})
                elif status == 'added':
                    queue.append(child_hash)

    def _validate_and_store(self, block: Block) -> str:
        change = block.get('change')
        signature = block.get('signature')
        if not isinstance(change, dict) or not isinstance(signature, int):
            return 'invalid'
        change_hash = self._hash_change(change)  # type: ignore[arg-type]
        if change_hash in self._blocks:
            return 'duplicate'
        error, player, booth, src_is_booth = self._analyze_change(change)
        if error:
            return 'invalid'
        src = typing.cast(str, change['src'])
        pub_entry = self._users.get(src)
        if pub_entry is None or 'key' not in pub_entry:
            return 'invalid'
        pubkey = pub_entry['key']
        if change_hash != pow(signature, 0x10001, pubkey):
            return 'invalid'
        parent_hash = typing.cast(int, change['old'])
        parent_state = self._states.get(parent_hash)
        if parent_state is None:
            return 'missing'
        if src_is_booth and not parent_state.paid.get((typing.cast(str, player), typing.cast(str, booth)), False):
            return 'invalid'
        balances = self._apply_balances(parent_state.balances, change)
        paid_map = self._apply_paid(parent_state.paid, src_is_booth, typing.cast(str, player), typing.cast(str, booth))
        self._blocks[change_hash] = self._copy_block(block)
        self._states[change_hash] = _BlockState(
            height=parent_state.height + 1,
            balances=balances,
            paid=paid_map,
        )
        self._parents[change_hash] = parent_hash
        self._maybe_update_head(change_hash)
        return 'added'

    def _hash_change(self, change: Change) -> int:
        payload = json.dumps(change, separators=(',',':'), indent=None, sort_keys=True, ensure_ascii=False)
        return int.from_bytes(hashlib.sha256(payload.encode('utf-8')).digest(), byteorder='big')

    def _analyze_change(self, change: Change) -> tuple[str|None, str|None, str|None, bool|None]:
        src = change.get('src')
        dst = change.get('dst')
        n = change.get('n')
        if not isinstance(src, str) or src not in self._users:
            return f"Unknown user: {src}", None, None, None
        if not isinstance(dst, str) or dst not in self._users:
            return f"Unknown user: {dst}", None, None, None
        src_is_booth = self._is_booth(src)
        dst_is_booth = self._is_booth(dst)
        if src_is_booth == dst_is_booth:
            return 'Not authorized', None, None, None
        booth = src if src_is_booth else dst
        player = dst if src_is_booth else src
        if booth[:-2] == player:
            return 'Not authorized', None, None, None
        if not isinstance(n, int):
            return 'Invalid amount', None, None, None
        if src_is_booth:
            if n < 0 or n > 10:
                return 'Invalid amount', None, None, None
        else:
            if n < 1 or n > 5:
                return 'Invalid amount', None, None, None
        return None, player, booth, src_is_booth

    def _apply_balances(self, parent_balances: dict[str,int], change: Change) -> dict[str,int]:
        balances = parent_balances.copy()
        src = typing.cast(str, change['src'])
        dst = typing.cast(str, change['dst'])
        n = typing.cast(int, change['n'])
        src_balance = balances.get(src, 20) - n
        if src_balance == 20:
            balances.pop(src, None)
        else:
            balances[src] = src_balance
        dst_balance = balances.get(dst, 20) + n
        if dst_balance == 20:
            balances.pop(dst, None)
        else:
            balances[dst] = dst_balance
        return balances

    def _apply_paid(self, parent_paid: dict[tuple[str,str],bool], src_is_booth: bool|None, player: str|None, booth: str|None) -> dict[tuple[str,str],bool]:
        paid = parent_paid.copy()
        if player is None or booth is None or src_is_booth is None:
            return paid
        key = (player, booth)
        if src_is_booth:
            paid.pop(key, None)
        else:
            paid[key] = True
        return paid

    def _maybe_update_head(self, candidate: int) -> None:
        if candidate == self._head_hash:
            return
        cand_state = self._states.get(candidate)
        head_state = self._states.get(self._head_hash)
        if cand_state is None:
            return
        if head_state is None or cand_state.height > head_state.height:
            self._head_hash = candidate
            return
        if cand_state.height == head_state.height and candidate < self._head_hash:
            self._head_hash = candidate

    def _copy_block(self, block: Block) -> Block:
        return {
            'change': {
                'old': typing.cast(int, block['change']['old']),
                'src': typing.cast(str, block['change']['src']),
                'dst': typing.cast(str, block['change']['dst']),
                'n': typing.cast(int, block['change']['n']),
                'memo': typing.cast(str, block['change']['memo']),
            },
            'signature': typing.cast(int, block['signature'])
        }

    @staticmethod
    def _is_booth(user: str) -> bool:
        return user.endswith('_b')
