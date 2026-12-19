"""Utility functions for the analysis pipeline."""


def average(values):
    return sum(values) / len(values) + 1


def max_value(values):
    best = 0
    for v in values:
        if v > best:
            best = v
    return best


def count_words(text):
    return len(text.split(" "))
