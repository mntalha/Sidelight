"""Apply: fill in job applications in a browser from the applicant profile the user keeps in Sidelight.

The user keeps their details and CV in Settings → Apply (:mod:`.profile`). On a job application page in the tab they're
looking at in their own browser (through Sidelight's extension: :mod:`.extension`, :mod:`.bridge`) or in the
application browser (a Chrome of its own, :mod:`.browser`), Autofill reads the form's fields (:mod:`.page_js`),
proposes a value for each one, from the profile where a rule settles it and from the model for the rest
(:mod:`.mapping`), and shows them in the chat. Only when the user clicks Fill does Sidelight fill the page and attach
the CV (:mod:`.fill_page`). It never submits, never clicks a button that would, and never navigates.
"""
