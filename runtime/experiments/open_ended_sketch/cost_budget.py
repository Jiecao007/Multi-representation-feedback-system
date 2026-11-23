"""Atomic per-profile API spending ceiling, shared by service and learner workers.

Budget mode permits Luna/Sol and Claude Haiku/Sonnet 5.5 at standard global
rates, with optional fixed-prefix cache writes and zero SDK retries. The
transport counts images/schema before reserving input plus the full output cap;
cache-enabled requests reserve cold writes conservatively at 1.25x input.
Claude's count is documented as an estimate: reserve an extra 10% (at least
1024 tokens). This is a conservative local guard, not a provider billing cap.
Unknown/failed requests retain their reservation. Never auto-reset a ledger on
restart. Amounts are integer billionths of a US dollar.
"""
from contextlib import contextmanager
import json
import math
from pathlib import Path
import sqlite3
import uuid

UNITS = 1_000_000_000
PROFILE_LIMIT = UNITS // 2
MAX_INPUT = 922_000
MAX_OUTPUT = 8_000
RATES = {'gpt-6-luna': ((100,500,10),(200,750,20)),
         'gpt-6.1-sol': ((2000,10000,100),(4000,15000,200)),
         'gpt-6.2-sol': ((2000,10000,100),(4000,15000,200)),
         'claude-haiku-5-5': ((100,500,10),(500,2500,50)),
         'claude-sonnet-5-5': ((2000,10000,100),(2000,10000,100))}
INPUT_PRICE_THRESHOLDS = {'gpt-6-luna': 272_000, 'gpt-6.1-sol': 272_000,
                          'gpt-6.2-sol': 272_000,
                          'claude-haiku-5-5': 100_000, 'claude-sonnet-5-5': 100_000}


def rates_for(model, input_tokens):
    return RATES[model][int(input_tokens > INPUT_PRICE_THRESHOLDS[model])]


def input_token_bound(model, count):
    if type(count) is not int or not 0 <= count <= MAX_INPUT:
        raise BudgetExceeded('A valid API input-token count is required before reserving this request.')
    if model.startswith('claude-'):
        count += max(1024, (count + 9) // 10)
    if count > MAX_INPUT:
        raise BudgetExceeded('Input count plus safety allowance exceeds the supported budget bound.')
    return count


class BudgetExceeded(ValueError):
    pass


class CostBudget:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()

    @contextmanager
    def transaction(self):
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            connection.execute('COMMIT')
        except BaseException:
            if connection.in_transaction:
                connection.execute('ROLLBACK')
            raise
        finally:
            connection.close()

    def initialize(self, accounts):
        accounts = list(accounts)
        if not accounts or len(set(accounts)) != len(accounts) or any(not isinstance(a, str) or not a.strip() for a in accounts):
            raise ValueError('Budget profiles must have unique nonempty IDs.')
        if self.path.exists():
            raise ValueError('Budget ledger already exists; retain it and use a fresh run directory.')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute('CREATE TABLE accounts (id TEXT PRIMARY KEY, spent INTEGER NOT NULL, held INTEGER NOT NULL)')
            db.execute('CREATE TABLE requests (id TEXT PRIMARY KEY, accounts TEXT NOT NULL, held_each INTEGER NOT NULL, '
                       'status TEXT NOT NULL, response_id TEXT, usage TEXT, charged_each INTEGER, '
                       'model TEXT NOT NULL, input_bound INTEGER NOT NULL, output_bound INTEGER NOT NULL)')
            db.executemany('INSERT INTO accounts VALUES (?,0,0)', [(a,) for a in accounts])

    def reserve(self, accounts, model, output_cap, *, input_tokens=None, cache_write=False):
        if model not in RATES or type(output_cap) is not int or not 1 <= output_cap <= MAX_OUTPUT:
            raise BudgetExceeded('The $0.50 budget permits Luna/Sol or Claude Haiku/Sonnet 5.5 with at most 8000 output tokens.')
        if input_tokens is None and model == 'gpt-6-luna':
            input_tokens = MAX_INPUT  # Conservative legacy/offline caller.
        input_tokens = input_token_bound(model, input_tokens)
        accounts = list(accounts)
        if not accounts or len(set(accounts)) != len(accounts):
            raise BudgetExceeded('A paid request needs one or more distinct registered budget profiles.')
        input_rate, output_rate, _ = rates_for(model, input_tokens)
        # A cold static-prefix cache can write at 1.25x ordinary input price.
        # Reserve the worst case for ALL counted input; hits settle cheaper.
        each = math.ceil((input_tokens * input_rate * (5 if cache_write else 4)
                          + output_cap * output_rate * 4) / (4 * len(accounts)))
        ticket = uuid.uuid4().hex
        with self.transaction() as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(requests)')}
            if 'cache_write_allowed' not in columns:
                db.execute('ALTER TABLE requests ADD COLUMN cache_write_allowed INTEGER NOT NULL DEFAULT 0')
            mismatches = db.execute("SELECT accounts FROM requests WHERE status='usage_mismatch'")
            if any(set(accounts).intersection(json.loads(row[0])) for row in mismatches):
                raise BudgetExceeded('Unreconciled provider usage blocks further spending for this profile.')
            for account in accounts:
                row = db.execute('SELECT spent,held FROM accounts WHERE id=?', (account,)).fetchone()
                if row is None:
                    raise BudgetExceeded('Unknown budget profile; no request was sent.')
                if sum(row) + each > PROFILE_LIMIT:
                    raise BudgetExceeded('Budget limit reached for ' + account + '; no request was sent. '
                                         'The unfinished trajectory must be retained as budget_stopped.')
            for account in accounts:
                db.execute('UPDATE accounts SET held=held+? WHERE id=?', (each, account))
            db.execute('INSERT INTO requests (id,accounts,held_each,status,response_id,usage,charged_each,model,input_bound,output_bound,cache_write_allowed) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (ticket, json.dumps(accounts), each, 'reserved', None, None, None, model, input_tokens, output_cap, int(cache_write)))
        return ticket

    def settle(self, ticket, response):
        usage = getattr(response, 'usage', None)
        if usage is None:
            return  # Unknown billing: keep the full reservation.
        try:
            usage = usage.model_dump() if hasattr(usage, 'model_dump') else dict(usage)
        except (TypeError, ValueError):
            return
        count = usage.get('input_tokens')
        output = usage.get('output_tokens')
        if type(count) is not int or type(output) is not int or count < 0 or output < 0:
            return
        mismatch = None
        with self.transaction() as db:
            columns = {r[1] for r in db.execute('PRAGMA table_info(requests)')}
            allowed_column = 'cache_write_allowed' if 'cache_write_allowed' in columns else '0'
            row = db.execute('SELECT accounts,held_each,status,model,input_bound,output_bound,' + allowed_column + ' FROM requests WHERE id=?', (ticket,)).fetchone()
            if row is None or row[2] != 'reserved':
                raise ValueError('Budget receipt is missing or already settled.')
            accounts, held = json.loads(row[0]), row[1]
            if row[3].startswith('claude-'):
                # Anthropic reports ordinary, cache-read and cache-creation
                # input separately; OpenAI's input_tokens includes all three.
                cached = usage.get('cache_read_input_tokens')
                write = usage.get('cache_creation_input_tokens')
                cached, write = (0 if n is None else n for n in (cached, write))
                if any(type(n) is not int or n < 0 for n in (cached, write)):
                    return
                count += cached + write
            else:
                detail = usage.get('input_tokens_details') or {}
                if not isinstance(detail, dict):
                    return
                cached, write = detail.get('cached_tokens'), detail.get('cache_write_tokens')
                cached, write = (0 if n is None else n for n in (cached, write))
                if any(type(n) is not int or n < 0 for n in (cached, write)) or cached + write > count:
                    return
            # Only the explicitly selected short-lived 1.25x writes are allowed.
            write_detail = (usage.get('cache_creation') or {}) if row[3].startswith('claude-') else (detail.get('cache_write_tokens_details') or {})
            long_write = write_detail.get('ephemeral_1h_input_tokens', 0) if row[3].startswith('claude-') else write_detail.get('ttl_12h_tokens', 0)
            supported_write = not write or bool(row[6]) and not long_write
            returned_model = getattr(response, 'model', row[3])
            if returned_model != row[3]:
                mismatch = 'The provider returned a different model; reservation retained.'
            elif count > row[4] or output > row[5] or not supported_write:
                mismatch = 'Usage differs from the counted input/output/cache bounds; reservation retained.'
            ordinary_rate, output_rate, read_rate = rates_for(returned_model if returned_model in RATES else row[3], count)
            charged = math.ceil(((count-cached-write)*ordinary_rate*4 + cached*read_rate*4
                                 + write*ordinary_rate*5 + output*output_rate*4) / 4)
            each = math.ceil(charged/len(accounts))
            if each > held:
                mismatch = 'Provider usage exceeded the reserved bound; reservation retained.'
            if mismatch:
                # Preserve billed usage even on a provider/count discrepancy.
                # For supported models without unexpected writes, that price is
                # known: charge it and block future reservations. Other cases
                # keep the hold and raw usage for explicit reconciliation.
                known_charge = returned_model in RATES and supported_write
                if known_charge:
                    for account in accounts:
                        db.execute('UPDATE accounts SET held=held-?,spent=spent+? WHERE id=?', (held, each, account))
                    mismatch = 'Provider usage violated a reservation bound; actual cost recorded and further spending blocked.'
                db.execute('UPDATE requests SET status=?,response_id=?,usage=?,charged_each=? WHERE id=?',
                           ('usage_mismatch', getattr(response, 'id', None), json.dumps(usage),
                            each if known_charge else None, ticket))
            else:
                for account in accounts:
                    db.execute('UPDATE accounts SET held=held-?,spent=spent+? WHERE id=?', (held, each, account))
                db.execute('UPDATE requests SET status=?,response_id=?,usage=?,charged_each=? WHERE id=?',
                           ('charged', getattr(response, 'id', None), json.dumps(usage), each, ticket))
        if mismatch:
            raise BudgetExceeded(mismatch)
        return True  # Only a fully reconciled receipt permits an output-limit retry.

    def summary(self):
        with self.transaction() as db:
            profiles = {a:dict(spent_usd=s/UNITS, uncertain_or_inflight_usd=h/UNITS,
                               maximum_committed_usd=(s+h)/UNITS, limit_usd=.5)
                        for a,s,h in db.execute('SELECT id,spent,held FROM accounts ORDER BY id')}
            columns={row[1] for row in db.execute('PRAGMA table_info(requests)')}
            extra='model,input_bound,output_bound' if 'model' in columns else "'gpt-6-luna',NULL,NULL"
            extra += ',cache_write_allowed' if 'cache_write_allowed' in columns else ',0'
            requests = [dict(ticket=a, profiles=json.loads(b), status=c, response_id=d,
                             charged_each_usd=charge/UNITS if charge is not None else None,
                             usage=json.loads(usage) if usage else None,
                             model=m,input_token_bound=i,output_token_bound=o,cache_write_allowed=bool(cw))
                        for a,b,c,d,charge,usage,m,i,o,cw in db.execute(
                            'SELECT id,accounts,status,response_id,charged_each,usage,'+extra+' FROM requests')]
        return dict(format='profile-cost-budget-v4-static-cache', profiles=profiles, requests=requests,
                    completion_note='budget_stopped is unfinished, never successful completion',
                    rates_checked='2026-11-14', pricing_source='https://developers.openai.com/api/docs/pricing',
                    pricing_sources={'openai':'https://developers.openai.com/api/docs/pricing',
                                     'anthropic':'https://platform.claude.com/docs/en/about-claude/pricing'},
                    anthropic_input_policy='API estimate + max(1024 tokens, ceil(10%)); not a provider billing cap')
