"""Smoke test for a new install. Only synthetic events, no user archive."""
from core import Match, Reader

def main():
    match = Match(7, review=False, seat=0)
    try:
        assert match.actionable and match.view()['left']==69
        for bot in 'ABC':
            reader=Reader(0,bot)
            try:
                result=reader.run(match.history,True)
                assert set(result).intersection(match.opts[0])
                print(bot, len(result), 'candidates')
            finally:
                reader.close()
        match.step(next(k for k in match.opts[0] if k.startswith('dahai:')))
        for _ in range(16):
            if match.actionable or match.hold:break
            match.step()
        assert not match.botErrors
        print('OK',match.seq,'steps')
    finally:
        match.close()
if __name__=='__main__':main()
