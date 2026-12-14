"""
Train the inference model one final time and SAVE it to a file,
so the Googly server can load it and tag live users with ad segments.

Run from the training folder:
    venv/bin/python save_model.py
"""

from pathlib import Path

import joblib  # saves/loads python objects (like a trained model) to/from a file
import pandas as pd

# reuse the exact same pieces from train.py, so the server gets EXACTLY the model train.py evaluates
from train import ATTRIBUTES, load_users, load_labels, user_text, make_vectorizer, make_model

# save the model straight into the project folder (one level up from training/), next to app.py
OUT = Path(__file__).resolve().parent.parent / "model.joblib"


def main():
    # train on train + dev together (same as the final predictions.csv model in train.py)
    users = pd.concat([load_users("train"), load_users("dev")], ignore_index=True)
    labels = pd.concat([load_labels("train"), load_labels("dev")], ignore_index=True)

    # step 1: learn the vocabulary + IDF weights from everyone's search text
    vec = make_vectorizer()
    X = vec.fit_transform(user_text(users))

    # step 2: train one classifier per attribute (9 total), all on the same X
    classifiers = {}
    for attr in ATTRIBUTES:
        clf = make_model()
        clf.fit(X, labels[attr])
        classifiers[attr] = clf
        print(f"trained {attr}: classes = {list(clf.classes_)}")

    # step 3: put everything the server needs into one dict and write it to disk
    # compress=3 -> smaller file, so it uploads to AWS faster
    joblib.dump({"vectorizer": vec, "classifiers": classifiers}, OUT, compress=3)
    print(f"saved model to {OUT}")


if __name__ == "__main__":
    main()