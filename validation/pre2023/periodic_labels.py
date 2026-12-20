"""Claude's labels for the 2020-2022 10-K / 10-Q passages, by filing.

Every passage of these filings was read; filings not listed report no insider plan.
Each plan: (name, action, plan_date, plan_end_date, total shares). Dates the filing
gives only as a month are None.
"""

N = None
PLANS = {
    "0001159167-21-000008": [(n, "adopt", N, N, N) for n in (
        "Colin Angle", "Glen Weinstein", "Mohamad Ali", "Elisha Finney", "Rueybin Kao", "Michelle Stacy")],
    "0001159167-22-000009": [(n, "adopt", N, N, N) for n in (
        "Colin Angle", "Glen Weinstein", "Mohamad Ali", "Deborah Ellinger")],
    "0001467623-22-000015": [("Mr. Houston", "adopt", N, N, 2100000)],  # the plan sells the 2.1m vested shares; a judgement call
    "0001467623-22-000027": [("Mr. Houston", "adopt", N, N, N)],
    "0000093410-20-000020": [
        ("Michael K. Wirth", "adopt", N, N, 132000), ("R. Hewitt Pate", "adopt", N, N, 173000),
        ("Colin E. Parfitt", "adopt", N, N, 32425)],
    "0000093410-21-000015": [
        ("Michael K. Wirth", "adopt", N, N, 105000), ("Pierre R. Breber", "adopt", N, N, 37000),
        ("James W. Johnson", "adopt", N, N, 167500), ("Colin E. Parfitt", "adopt", N, N, 15000)],
    "0000093410-21-000036": [
        ("James W. Johnson", "adopt", N, N, 78000), ("R. Hewitt Pate", "adopt", N, N, 391450),
        ("David A. Inchausti", "adopt", N, N, 5600)],
    "0000093410-22-000075": [
        ("Pierre R. Breber", "adopt", N, N, 25000), ("James W. Johnson", "adopt", N, N, 183666)],
    "0000215466-20-000102": [("Mitchell J. Krebs", "adopt", "2020-03-04", N, 200000)],
    "0000355811-20-000043": [
        ("Steve Downing", "adopt", "2020-11-04", "2021-10-15", 41188),
        ("Kevin Nash", "adopt", "2020-11-04", "2022-03-15", 39288),
        ("Matt Chiodo", "adopt", "2020-11-04", "2021-04-14", 5000),
        ("Neil Boehm", "adopt", "2020-11-04", "2021-04-14", 22021)],
    "0000355811-22-000043": [
        ("Steve Downing", "adopt", "2022-11-01", "2023-03-01", 114038),
        ("Kevin Nash", "adopt", "2022-11-01", "2023-03-01", 25227),
        ("Matt Chiodo", "adopt", "2022-11-01", "2023-03-01", 16394),
        ("Neil Boehm", "adopt", "2022-11-01", "2023-04-15", 21358),
        ("Scott Ryan", "adopt", "2022-11-01", "2023-03-01", 18996)],
    "0001289419-20-000161": [
        ("Bevin Desmond", "adopt", "2020-06-03", "2020-12-31", 7000),
        ("Joe Mansueto", "adopt", "2019-11-05", "2021-04-30", 1600000)],
    "0001289419-21-000186": [
        ("Daniel Dunn", "adopt", "2021-05-26", "2021-12-28", 600),
        ("Steve Kaplan", "adopt", "2021-05-11", "2021-11-11", 2000),
        ("Joe Mansueto", "adopt", "2020-11-19", "2022-04-30", 1600000),
        ("Caroline Tsay", "adopt", "2021-03-08", "2022-05-31", 835)],
    "0001289419-21-000261": [
        ("Steve Kaplan", "adopt", "2021-05-11", "2021-11-11", 2000),
        ("Joe Mansueto", "adopt", "2020-11-19", "2022-04-30", 1600000),
        ("Caroline Tsay", "adopt", "2021-03-08", "2022-05-31", 835)],
    "0001289419-22-000014": [
        ("Bevin Desmond", "adopt", "2021-11-29", "2022-10-31", 20000),
        ("Joe Mansueto", "adopt", "2022-03-09", "2022-11-02", 400000)],
}  # fmt: skip
