# On Call Driver

Car marketplace built with Django. Customers book cars, schedule visits and pay by MTN MoMo, Airtel Money, bank transfer or cash.

## Start

```
python -m venv myenviron
myenviron\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Run the tests with `python manage.py test payment`.

## Payments

1. The customer books a car or a visit and is sent to the payment page.
2. They choose a method, send the money, and enter their transaction ID.
3. An accountant, manager or admin records the transactions received at `/payments/desk/`.
4. A payment is confirmed when the ID and the amount match. Each ID works once.

Set the payment codes, bank account and waiting time in Site Settings (`/admin/settings/`).

## Email

Password reset emails need these environment variables. Without `EMAIL_HOST`, emails are printed in the server window.

`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`

## Before going online

Set `DEBUG = False`, change `SECRET_KEY`, set `ALLOWED_HOSTS`, and use strong staff passwords.
