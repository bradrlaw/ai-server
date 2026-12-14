# Working the Puzzle

## Step 0: State the assumptions I'm using

The puzzle gives 5 researchers, 5 conferences, 5 months, 5 subfields. Two of these are explicitly stated to be one‑to‑one:

- **"Each researcher works on a different subfield"** → subfields are a bijection.
- **"Each conference happens in a different month"** → conference↔month is a bijection.

For researchers↔conferences, the puzzle doesn't say it outright, but the whole structure (5×5×5) is built as a bijection, and I'll flag at the end what happens if you don't assume it. **Assumption: each of the five conferences has exactly one paper.** If this assumption is wrong, the puzzle isn't just contradictory, it's ill‑posed (see the final note).

I'll also use: **calendar order = January < March < June < August < October.**

---

## Step 1: Facts that are given directly, no inference needed

| Clue | Direct fact |
|---|---|
| 1 | Ada → NeurIPS; Ada → Computer Vision |
| 11 | Clara → NLP |
| 2 | The NLP paper → June, so **Clara → June** |
| 8 | **Ben → August** |
| 12 | ICML → March |
| 7 | Theory → ACL |
| 5 | Robotics → ICLR |
| 6 | Eli → January or October |
| 3 | Ben ∉ {ACL, EMNLP}; Ben ∉ {Theory, Robotics} |
| 9 | EMNLP ≠ January |
| 10 | Dana ≠ Computer Vision |
| 4 | month(Clara) < month(Dana) |

Note the chaining in clues 11 + 2: Clara's paper is NLP, and the NLP paper is in June, therefore **Clara presented in June**. That's a two‑link deduction, and it's the engine of everything that follows.

---

## Step 2: Determine Ben's conference

Ben cannot be at:
- **ACL** (clue 3),
- **EMNLP** (clue 3),
- **NeurIPS** (that's Ada's — bijection),
- **ICML** — because ICML is in March (clue 12) and Ben is in August (clue 8), and months are distinct.

Only one conference is left: **Ben → ICLR.**

## Step 3: Determine Ben's subfield

Ben is not on Theory or Robotics (clue 3). Not on NLP (Clara's), not on Computer Vision (Ada's). The only remaining subfield is:

**Ben → Reinforcement Learning.**

## Step 4: ⚠️ CONTRADICTION #1

Clue 5 says **the Robotics paper was presented at ICLR**. Since each conference has exactly one paper, the sole ICLR paper must be the Robotics paper.

But Step 2 forced Ben to ICLR, and Step 3 forced Ben to be the Reinforcement Learning researcher. So the ICLR slot is occupied by an RL paper, not a Robotics paper.

**Clue 5 is unsatisfiable given clues 1, 2, 3, 8, 11, and 12.** This branch has no escape: every alternative for Ben's conference was eliminated by an explicit clue, and every alternative for Ben's subfield was eliminated by an explicit clue.

---

## Step 5: An *independent* contradiction — let's keep going anyway

It's worth checking whether the puzzle fails for one bad clue or several, so let's derive the month assignment independently.

- **Clara = June** (Step 1).
- **Dana:** clue 4 says Dana's month comes after Clara's June. So Dana ∈ {August, October}. August is Ben's (clue 8), so **Dana = October**.
- **Eli:** clue 6 says January or October. October is Dana's, so **Eli = January**.
- **Ada:** the only month left is **March**.

So the month assignment is *completely forced*:

| Month | January | March | June | August | October |
|---|---|---|---|---|---|
| Researcher | Eli | **Ada** | Clara | Ben | Dana |

## Step 6: ⚠️ CONTRADICTION #2

Clue 1 says **Ada presented at NeurIPS**, and Step 5 forces **Ada into March**. But clue 12 says **ICML is in March**. Since conference↔month is a bijection, the March slot belongs to ICML and cannot also belong to NeurIPS.

**Clue 1 and clue 12 are jointly unsatisfiable given clues 4, 6, 8, and 11.**

---

## Conclusion: the puzzle is inconsistent — it has **no solution**

There are two *independent* contradictions, each derived from a different chain of clues:

1. **Ben must be at ICLR** (forced), but **ICLR must host Robotics** (clue 5) while **Ben must be RL** (forced). 
2. **Ada must be in March** (forced), but **March is ICML** (clue 12) and **Ada is at NeurIPS** (clue 1).

Because contradiction #2 alone kills the puzzle regardless of #1, no amount of rearranging fixes this. I therefore **cannot give a valid final table for the puzzle as written** — any table I produced would violate at least one clue.

### What *is* forced (partial answer)

Even in an inconsistent puzzle, the forced deductions are still informative:

| Researcher | Conference | Month | Subfield | Status |
|---|---|---|---|---|
| Ada | NeurIPS | **March** | Computer Vision | ❌ March = ICML (clue 12) |
| Ben | **ICLR** | August | Reinforcement Learning | ❌ ICLR must be Robotics (clue 5) |
| Clara | ? | June | NLP | ✔ consistent so far |
| Dana | ? | **October** | not CV | ✔ consistent so far |
| Eli | ? | **January** | ? | ✔ consistent so far |

The month grid is uniquely determined; it's the conference↔month mapping that breaks.

---

## Optional: the minimal repair, and why it's still not clean

A single change makes the puzzle consistent: **if clue 12 read "ICML was in August" instead of "March."** That fixes both contradictions at once — Ben then lands at ICML in August (freeing ICLR for Robotics), and Ada's forced March becomes NeurIPS.

That repaired puzzle yields:

| Researcher | Conference | Month | Subfield |
|---|---|---|---|
| Ada | NeurIPS | March | Computer Vision |
| Ben | ICML | August | Reinforcement Learning |
| Clara | EMNLP | June | NLP |
| Dana | ICLR | October | Robotics |
| Eli | ACL | January | Theory |

*(Verification: 1 ✔ Ada/NeurIPS/CV; 2 ✔ NLP=Clara=June; 3 ✔ Ben at ICML, on RL; 4 ✔ June < October; 5 ✔ Robotics=Dana=ICLR; 6 ✔ Eli=January; 7 ✔ Theory=Eli=ACL; 8 ✔ Ben=August; 9 ✔ EMNLP=June; 10 ✔ Dana≠CV; 11 ✔ Clara=NLP; 12′ ✔ ICML=August.)*

**But even this repair is not a good puzzle:** swapping Dana and Eli's conferences also works (Dana → ACL/Theory in October, Eli → ICLR/Robotics in January), so the repaired puzzle has **two solutions**. That strongly suggests the puzzle as given contains more than one typo, and that "ICML in March" wasn't the only broken clue.

---

## Final note on the bijection assumption

If you *don't* require each conference to host exactly one paper, solutions do exist — but only degenerate ones (e.g., two researchers at NeurIPS, two at ICLR, nobody at EMNLP), and the puzzle becomes massively underdetermined rather than solvable. So under either reading — strict bijection or not — **the puzzle as stated has no unique, well-defined answer.** The honest verdict is: **the clue set is contradictory.**