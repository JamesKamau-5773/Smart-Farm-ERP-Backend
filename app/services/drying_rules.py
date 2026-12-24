"""Every number of the drying rules, in one place. No other module repeats them."""
from decimal import Decimal

# When to dry: days before the expected calving (the farm's setting).
DEFAULT_DAYS_TO_DRY = 60
MIN_DAYS_TO_DRY = 30
MAX_DAYS_TO_DRY = 90
SHORT_DRY_PERIOD_DAYS = 45      # below it the setting is saved with a warning

# Reminders.
UPCOMING_DAYS = 14              # "upcoming" starts, and the first reminder goes out, this long before
OVERDUE_REMINDER_DAYS = 7       # then on the day, then this often while overdue

# Has she dried by herself? Only ever a question for a person.
LOW_MILK_LITRES = Decimal('1')  # a day's total at or under this is low
LOW_MILK_DAYS = 5               # her last recorded days, all low: suspected_dry
MISSING_RECORD_DAYS = 5         # whole days without a record while other cows had one: missing_records
STILL_MILKING_HIDES_DAYS = 14   # "still milking" hides the question, the day of the answer included
