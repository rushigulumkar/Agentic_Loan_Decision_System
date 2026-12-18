# Twenty additional investor-demo applications

These are fictional personal-loan scenarios, added to the original four walkthrough applications (24 total). All are submitted through the borrower API and evaluated by the decision engine. Labels describe their inputs; observed approval or review outcomes remain subject to the current checks and monitoring. They are not real lending-performance evidence.

Use **Explore the demo** on the borrower home page to open a case, or **Find an application** on the manager page to search its Demo number. All figures below are INR; income, existing EMIs and living costs are monthly.

| Application | Scenario | Income | Existing EMIs | Living costs | Loan amount | Tenure | Bank evidence |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| Demo 01 Strong salaried borrower | Strong salaried income | 125,000 | 9,000 | 28,000 | 350,000 | 36 months | Synthetic signed statements |
| Demo 02 No existing EMIs | Debt-free borrower | 95,000 | 0 | 22,000 | 220,000 | 24 months | Synthetic signed statements |
| Demo 03 Self-employed | Self-employed income | 130,000 | 12,000 | 32,000 | 420,000 | 48 months | Synthetic signed statements |
| Demo 04 Business owner | Business owner | 150,000 | 15,000 | 38,000 | 500,000 | 48 months | Synthetic signed statements |
| Demo 05 Minimum loan | Minimum amount, short tenure | 60,000 | 3,000 | 15,000 | 50,000 | 12 months | Synthetic signed statements |
| Demo 06 Long repayment | 60-month repayment period | 115,000 | 8,000 | 29,000 | 480,000 | 60 months | Synthetic signed statements |
| Demo 07 Short repayment | 12-month repayment period | 140,000 | 7,000 | 31,000 | 180,000 | 12 months | Synthetic signed statements |
| Demo 08 Maximum loan | Maximum product amount | 170,000 | 15,000 | 35,000 | 800,000 | 48 months | Synthetic signed statements |
| Demo 09 Missing bank evidence | Borrower must connect bank | 88,000 | 4,000 | 20,000 | 240,000 | 36 months | Missing |
| Demo 10 Income mismatch | Declared income exceeds bank evidence | 110,000 | 6,000 | 26,000 | 260,000 | 36 months | Different from declared figures |
| Demo 11 Undeclared debt | Bank evidence contains additional EMIs | 105,000 | 0 | 24,000 | 310,000 | 48 months | Different from declared figures |
| Demo 12 High EMI burden | Existing debt exceeds policy affordability | 100,000 | 48,000 | 23,000 | 320,000 | 36 months | Synthetic signed statements |
| Demo 13 High living costs | Living expenses fail affordability stress | 100,000 | 8,000 | 62,000 | 300,000 | 36 months | Synthetic signed statements |
| Demo 14 Income shock | Budget becomes unaffordable under income stress | 75,000 | 6,000 | 43,000 | 270,000 | 24 months | Synthetic signed statements |
| Demo 15 Elevated default risk | Minimum score with a large short loan | 102,000 | 10,000 | 24,000 | 610,000 | 24 months | Synthetic signed statements |
| Demo 16 Low credit score | Credit score below the policy minimum | 120,000 | 5,000 | 25,000 | 280,000 | 36 months | Synthetic signed statements |
| Demo 17 Politically exposed | PEP declaration requires policy review | 110,000 | 9,000 | 27,000 | 330,000 | 36 months | Synthetic signed statements |
| Demo 18 Aadhaar applicant | Alternative identity document | 95,000 | 5,000 | 23,000 | 210,000 | 24 months | Synthetic signed statements |
| Demo 19 Senior applicant | Senior applicant age-policy check | 85,000 | 7,000 | 21,000 | 190,000 | 36 months | Synthetic signed statements |
| Demo 20 Outside model range | Income outside the model reference | 310,000 | 20,000 | 65,000 | 650,000 | 60 months | Synthetic signed statements |

The original four remain Aarav Mehta (strong application), Diya Rao (affordability review), Kabir Shah (elevated risk) and Meera Iyer (missing bank evidence).

Only the explicit demo server creates these records and generates synthetic identity/statement evidence. The production API does not seed data or fabricate evidence. Seeds reset on restart; test runs create additional clearly named smoke-test cases, so reset the synthetic session after testing for a clean presentation.
