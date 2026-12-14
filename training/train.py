"""
  1. Turn each user's searches into one "document" of text.
  2. Vectorize that text with TF-IDF (word unigrams + bigrams).
  3. Train one class-balanced logistic-regression classifier per attribute (9 total).
  4. Report Macro-F1 on dev, then retrain on train+dev and write predictions.csv.

"""

import argparse
from pathlib import Path

import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score

DATA = Path(__file__).resolve().parent

ATTRIBUTES = [
    "gender", "age", "education", "household_income", "industry",
    "employment_status", "employer_size", "home_ownership", "parental_status",
]

def load_users(split):
    return pd.read_json(DATA / f"{split}.jsonl.gz", lines=True, dtype=False)


def load_labels(split):
    return pd.read_csv(DATA / f"{split}_labels.csv", dtype=str, keep_default_na=False)


# turn searches into one text “document”, throws away the timestamps and joins the queries
def user_text(users):
    """One document per user: all of their queries joined together.

    Repeated searches are kept on purpose: searching "campus parking pass"
    three times is a stronger signal than searching it once, and TF-IDF's
    term-frequency half will pick that up.
    """
    return users["searches"].map(lambda ss: " | ".join(s["query"] for s in ss))


# vectorize text above with TF-IDF (word unigrams + bigrams).
def make_vectorizer():
    # baseline is plain word unigrams + bigrams.
    # ngram_range=(1,2): counts single words and two-word phrases (“parking pass”).
    # min_df=2: ignores words only one user ever typed (mostly typos).
    # sublinear_tf=True: 100 searches of a word counts as more than 1, but not 100× more.
    return TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True)


def make_model():
    # baseline logistic regression, default settings.
    # balanced reweights each user’s mistake by how rare their class is
    # So getting a top_10 person wrong now costs about 6× as much as getting a lower_50 person wrong. The model can no longer get away with ignoring rare classes.
    return LogisticRegression(max_iter=2000, class_weight="balanced")


# train the weights using train_users and train_labels, then make predictions on eval_users
def fit_predict(train_users, train_labels, eval_users):
    """Fit the vectorizer + 9 classifiers on train, return predictions for eval."""
    vec = make_vectorizer()
    # Job 1: LEARN, using train_users
    X_train = vec.fit_transform(user_text(train_users))  # learn vocabulary + IDF on train only
    # Job 2: GUESS, for eval_users, continued in loop
    X_eval = vec.transform(user_text(eval_users))        # reuse it, never refit on eval data

    preds = pd.DataFrame({"client_id": eval_users["client_id"].values})
    for attr in ATTRIBUTES:
        clf = make_model()
        # Job 1: LEARN, using train_users + train_labels
        clf.fit(X_train, train_labels[attr])
        # Job 2: GUESS, for eval_users
        preds[attr] = clf.predict(X_eval)
    return preds


# now that we have predictions on eval_users, evaluate them based on dev_labels
def evaluate(preds, labels):
    print(f"{'attribute':<20}{'dev M-F1':>10}")
    scores = []
    for attr in ATTRIBUTES:
        score = f1_score(labels[attr], preds[attr], average="macro")
        scores.append(score)
        print(f"{attr:<20}{score:>10.3f}")
    print(f"{'mean':<20}{sum(scores) / len(scores):>10.3f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev-only", action="store_true")
    args = parser.parse_args()

    train_users, train_labels = load_users("train"), load_labels("train")
    dev_users, dev_labels = load_users("dev"), load_labels("dev")
    # quick check, rows must line up
    assert (train_users["client_id"].values == train_labels["client_id"].values).all()
    assert (dev_users["client_id"].values == dev_labels["client_id"].values).all()

    evaluate(fit_predict(train_users, train_labels, dev_users), dev_labels)
    if args.dev_only:
        return

    # final model, picked our settings using dev, so now fold dev into the training set and predict the unlabeled test users
    all_users = pd.concat([train_users, dev_users], ignore_index=True)
    all_labels = pd.concat([train_labels, dev_labels], ignore_index=True)
    test_users = load_users("test")
    preds = fit_predict(all_users, all_labels, test_users)
    preds.to_csv(DATA / "predictions.csv", index=False)
    print(f"wrote {len(preds)} rows to predictions.csv")


if __name__ == "__main__":
    main()
