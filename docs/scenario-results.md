# Applicant scenario results

Generated 2026-12-18 16:27 UTC by `python -m demo.scenarios` against a fresh synthetic demo (http://127.0.0.1:8790). 32 applicants went through the borrower page API (bank link, then application) and the full decision pipeline. Synthetic data only; this shows how the software routes applicants, not real credit performance.

## Totals

| Outcome | Actual | Applicant's own outcome (drift hold set aside) |
| --- | ---: | ---: |
| Auto-approved | 18 | 18 |
| Auto-rejected | 1 | 1 |
| Manual review | 13 | 13 |

## Why applications went to manual review

| Reason | Count |
| --- | ---: |
| Lending rules: Credit score below minimum | 3 |
| Model health: Outside model's tested range | 3 |
| Lending rules: EMI burden too high (FOIR) | 2 |
| Affordability stress test: Fails affordability stress test | 1 |
| Bank statements: Bank evidence missing | 1 |
| Bank statements: Income doesn't match bank | 1 |
| Bank statements: EMIs don't match bank | 1 |
| Lending rules: Politically exposed person | 1 |

## Every scenario

| # | Group | Scenario | Score | EMI | FOIR | Default risk / limit | Actual | Stopped by | Own outcome |
| --- | --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| S01 | Credit | Excellent credit score | 830 | 9,964 | 18.0% | 0.8% / 26.7% | Auto-approved |  | Auto-approved |
| S02 | Credit | Good credit score | 770 | 9,964 | 18.0% | 3.5% / 26.7% | Auto-approved |  | Auto-approved |
| S03 | Credit | At the policy minimum (720-724) | 721 | 9,964 | 18.0% | 11.3% / 26.7% | Auto-approved |  | Auto-approved |
| S04 | Credit | Just below the minimum (705-719) | 713 | 9,964 | 18.0% | N/A | Manual review | Lending rules: Credit score below minimum | Manual review |
| S05 | Credit | Poor credit score (630-680) | 666 | 9,964 | 18.0% | N/A | Manual review | Lending rules: Credit score below minimum | Manual review |
| S06 | Credit | Minimum score, large short loan | 724 | 28,244 | 36.2% | 29.0% / 26.7% | Auto-rejected |  | Auto-rejected |
| S07 | Affordability | High existing EMIs (FOIR over 50%) | 794 | 9,964 | 55.0% | N/A | Manual review | Lending rules: EMI burden too high (FOIR) | Manual review |
| S08 | Affordability | High living expenses | 792 | 9,964 | 18.0% | N/A | Manual review | Affordability stress test: Fails affordability stress test | Manual review |
| S09 | Affordability | Tight but affordable budget | 788 | 9,964 | 18.0% | 3.5% / 26.7% | Auto-approved |  | Auto-approved |
| S10 | Affordability | Maximum amount over 12 months | 787 | 71,079 | 79.1% | N/A | Manual review | Lending rules: EMI burden too high (FOIR) | Manual review |
| S11 | Affordability | Maximum amount over 60 months | 782 | 17,796 | 25.8% | 3.2% / 26.7% | Auto-approved |  | Auto-approved |
| S12 | Affordability | Small loan, short tenure | 796 | 4,442 | 12.4% | 1.5% / 26.7% | Auto-approved |  | Auto-approved |
| S13 | Affordability | No existing EMIs | 786 | 9,964 | 10.0% | 1.4% / 26.7% | Auto-approved |  | Auto-approved |
| S14 | Affordability | Very low declared expenses | 789 | 9,964 | 18.0% | 1.7% / 26.7% | Manual review | Model health: Outside model's tested range [living expenses] | Manual review |
| S15 | Income | Low income, small loan | 783 | 3,321 | 15.2% | 1.4% / 26.7% | Manual review | Model health: Outside model's tested range [income] | Manual review |
| S16 | Income | Lower-middle income | 793 | 6,643 | 19.4% | 1.6% / 26.7% | Auto-approved |  | Auto-approved |
| S17 | Income | High income | 781 | 9,964 | 10.0% | 8.5% / 26.7% | Manual review | Model health: Outside model's tested range [income, living expenses] | Manual review |
| S18 | Evidence | No bank connected | 786 | 9,964 | 18.0% | N/A | Manual review | Bank statements: Bank evidence missing | Manual review |
| S19 | Evidence | Declared income above bank income | 786 | 9,964 | 18.0% | N/A | Manual review | Bank statements: Income doesn't match bank | Manual review |
| S20 | Evidence | Hidden EMIs found in bank statements | 784 | 9,964 | 10.0% | N/A | Manual review | Bank statements: EMIs don't match bank | Manual review |
| S21 | Identity | Aadhaar instead of PAN | 797 | 9,964 | 18.0% | 1.8% / 26.7% | Auto-approved |  | Auto-approved |
| S22 | Identity | Politically exposed person | 788 | 9,964 | 18.0% | N/A | Manual review | Lending rules: Politically exposed person | Manual review |
| S23 | Profile | Self-employed | 796 | 9,964 | 18.0% | 1.8% / 26.7% | Auto-approved |  | Auto-approved |
| S24 | Profile | Business owner | 787 | 9,964 | 18.0% | 2.3% / 26.7% | Auto-approved |  | Auto-approved |
| S25 | Profile | Age 21 | 785 | 9,964 | 18.0% | 2.4% / 26.7% | Auto-approved |  | Auto-approved |
| S26 | Profile | Age 58, 60-month loan | 786 | 6,673 | 14.7% | 1.7% / 26.7% | Auto-approved |  | Auto-approved |
| S27 | Profile | Age 72 | 781 | 9,964 | 18.0% | 2.7% / 26.7% | Auto-approved |  | Auto-approved |
| S28 | Profile | Female applicant | 792 | 9,964 | 18.0% | 2.0% / 26.7% | Auto-approved |  | Auto-approved |
| S29 | Profile | Gender: Other | 780 | 9,964 | 18.0% | 2.7% / 26.7% | Auto-approved |  | Auto-approved |
| S30 | Combined | Strong earner, maximum amount | 828 | 21,067 | 17.1% | 0.9% / 26.7% | Auto-approved |  | Auto-approved |
| S31 | Combined | Weak on every count | 647 | 9,964 | 50.0% | N/A | Manual review | Lending rules: Credit score below minimum | Manual review |
| S32 | Combined | Good credit, high expenses, long tenure | 786 | 6,673 | 14.7% | 2.9% / 26.7% | Auto-approved |  | Auto-approved |
