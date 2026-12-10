"""Static reference data: org chart, names, leave types, holidays.

The leave-type numbers here are what the database enforces. Keep them in sync
with docs/leave_policy.* so document answers and data answers agree.
"""

import datetime as dt

# --------------------------------------------------------------------------
# Leave types (codes are what the agent will see in SQL results)
# --------------------------------------------------------------------------
LEAVE_TYPES = [
    # code, name, annual_quota, max_carry_forward, max_consecutive_days, is_paid, description
    ("CL", "Casual Leave", 12, 0, 3, True,
     "Short personal leave. Max 3 consecutive working days. Lapses at year end."),
    ("SL", "Sick Leave", 12, 0, None, True,
     "Illness or medical appointments. Medical certificate needed beyond 2 days."),
    ("EL", "Earned Leave", 18, 15, 15, True,
     "Planned leave/vacation. Apply at least 7 days ahead. Up to 15 days carry forward."),
    ("ML", "Maternity Leave", 182, 0, 182, True,
     "26 weeks of paid maternity leave."),
    ("PL", "Paternity Leave", 5, 0, 5, True,
     "5 working days within 3 months of the child's birth."),
    ("LOP", "Leave Without Pay", None, 0, None, False,
     "Unpaid leave when paid balances are exhausted. Needs manager approval."),
]

# --------------------------------------------------------------------------
# Company holidays (India). Dates of lunar festivals are approximate.
# --------------------------------------------------------------------------
HOLIDAYS = [
    ("2026-01-01", "New Year's Day"),
    ("2026-01-26", "Republic Day"),
    ("2026-03-04", "Holi"),
    ("2026-04-03", "Good Friday"),
    ("2026-05-01", "Labour Day"),
    ("2026-08-15", "Independence Day"),
    ("2026-09-14", "Ganesh Chaturthi"),
    ("2026-10-02", "Gandhi Jayanti"),
    ("2026-10-20", "Dussehra"),
    ("2026-11-09", "Diwali"),
    ("2026-12-25", "Christmas"),
    ("2027-01-01", "New Year's Day"),
    ("2027-01-26", "Republic Day"),
    ("2027-03-22", "Holi"),
    ("2027-03-26", "Good Friday"),
    ("2027-05-01", "Labour Day"),
    ("2027-08-16", "Independence Day (observed)"),
    ("2027-09-04", "Ganesh Chaturthi"),
    ("2027-10-02", "Gandhi Jayanti"),
    ("2027-10-09", "Dussehra"),
    ("2027-10-29", "Diwali"),
    ("2027-12-25", "Christmas"),
]
HOLIDAYS = [(dt.date.fromisoformat(d), n) for d, n in HOLIDAYS]

# --------------------------------------------------------------------------
# Org chart: 6 departments, 80 people. Fixed "anchor" people make demos
# reproducible (Karthik manages Rahul and Priya, etc.); everyone else is
# generated from the name pools with a fixed seed.
# --------------------------------------------------------------------------
LOCATIONS = ["Bengaluru", "Pune", "Hyderabad", "Gurugram"]

# Each department: code, name, head (name, gender, title), teams.
# A team is (lead or None, member_title, member_count, [anchor members]).
# lead None => members report directly to the department head.
DEPARTMENTS = [
    {
        "code": "ENG", "name": "Engineering",
        "head": ("Ananya Iyer", "F", "VP Engineering"),
        "teams": [
            (("Karthik Reddy", "M", "Engineering Manager - Backend"), "Backend Engineer", 6,
             [("Rahul Sharma", "M", "Senior Backend Engineer"), ("Priya Nair", "F", "Backend Engineer")]),
            (("Sneha Kulkarni", "F", "Engineering Manager - Frontend"), "Frontend Engineer", 6, []),
            (("Imran Khan", "M", "QA & Platform Lead"), "QA Engineer", 6, []),
        ],
    },
    {
        "code": "SAL", "name": "Sales",
        "head": ("Rohan Malhotra", "M", "Head of Sales"),
        "teams": [
            (("Neha Gupta", "F", "Regional Sales Manager - North"), "Account Executive", 6, []),
            (("Suresh Pillai", "M", "Regional Sales Manager - South"), "Account Executive", 5, []),
        ],
    },
    {
        "code": "MKT", "name": "Marketing",
        "head": ("Meera Joshi", "F", "Head of Marketing"),
        "teams": [(None, "Marketing Specialist", 9, [])],
    },
    {
        "code": "HR", "name": "Human Resources",
        "head": ("Kavita Desai", "F", "HR Director"),
        "teams": [(None, "HR Business Partner", 7, [])],
    },
    {
        "code": "FIN", "name": "Finance",
        "head": ("Amit Bansal", "M", "Finance Controller"),
        "teams": [(None, "Financial Analyst", 9, [])],
    },
    {
        "code": "OPS", "name": "Operations",
        "head": ("Deepak Verma", "M", "Head of Operations"),
        "teams": [
            (("Lakshmi Menon", "F", "Facilities & IT Manager"), "Operations Associate", 6, []),
            (None, "Operations Analyst", 7, []),
        ],
    },
]
CEO = ("Vikram Rao", "M", "Chief Executive Officer", "OPS")

# Titles used for some members to make teams look less uniform.
SENIOR_PREFIX_PROB = 0.3

FIRST_NAMES_F = [
    "Aditi", "Aishwarya", "Anjali", "Bhavna", "Divya", "Farah", "Gayatri", "Isha",
    "Jyoti", "Kriti", "Lavanya", "Madhuri", "Nandini", "Pooja", "Radhika", "Ritu",
    "Sakshi", "Shreya", "Swati", "Tanvi", "Usha", "Vandana", "Yamini", "Zoya",
    "Pallavi", "Revathi", "Shalini", "Nikita", "Aparna", "Harini",
]
FIRST_NAMES_M = [
    "Aakash", "Abhishek", "Aditya", "Ajay", "Arjun", "Bharat", "Chirag", "Dev",
    "Gaurav", "Harsh", "Jatin", "Kunal", "Manish", "Nikhil", "Pranav", "Rajesh",
    "Sachin", "Sanjay", "Siddharth", "Tarun", "Varun", "Vivek", "Yash", "Zaid",
    "Ankit", "Mohit", "Naveen", "Ravi", "Sameer", "Tushar",
]
LAST_NAMES = [
    "Agarwal", "Bhat", "Chatterjee", "Das", "Fernandes", "Ghosh", "Hegde", "Jain",
    "Kapoor", "Krishnan", "Mishra", "Mukherjee", "Naidu", "Patel", "Prasad", "Rao",
    "Saxena", "Sen", "Shetty", "Singh", "Srinivasan", "Thakur", "Trivedi", "Yadav",
    "Banerjee", "Chopra", "D'Souza", "Kamath", "Pandey", "Raghavan",
]

LEAVE_REASONS = {
    "CL": ["Personal work", "Family function", "Bank and documentation work",
           "Moving house", "Child's school event", "Attending a wedding",
           "Vehicle registration at RTO", "Personal errand"],
    "SL": ["Fever", "Viral infection", "Migraine", "Food poisoning",
           "Doctor's appointment", "Dental procedure", "Back pain", "Cold and cough"],
    "EL": ["Family vacation", "Trip to hometown", "Holiday with family",
           "Travelling abroad", "Festival at home", "Personal time off",
           "Sister's wedding", "Trek in the Himalayas"],
    "LOP": ["Extended family emergency", "Personal reasons", "Visa appointment travel"],
    "PL": ["Birth of child"],
    "ML": ["Maternity"],
}
