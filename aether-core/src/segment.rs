pub struct Segment {
    pub start: u64,
    pub current: u64,
    pub end: u64,
}

impl Segment {
    pub fn new(start: u64, end: u64) -> Self {
        Self {
            start,
            current: start,
            end,
        }
    }

    pub fn total_bytes(&self) -> u64 {
        Self::inclusive_length(self.start, self.end)
    }

    pub fn remaining_bytes(&self) -> u64 {
        Self::inclusive_length(self.current.max(self.start), self.end)
    }

    pub fn progress_pct(&self) -> f64 {
        let total = self.total_bytes();
        if total == 0 {
            return 100.0;
        }
        let done = self.current.saturating_sub(self.start).min(total);
        done as f64 / total as f64 * 100.0
    }

    fn inclusive_length(start: u64, end: u64) -> u64 {
        end.checked_sub(start)
            .map_or(0, |difference| difference.saturating_add(1))
    }
}

#[cfg(test)]
mod tests {
    use super::Segment;

    #[test]
    fn inclusive_bounds_and_progress() {
        let mut segment = Segment::new(10, 13);
        assert_eq!(segment.total_bytes(), 4);
        for (current, remaining, progress) in [
            (9, 4, 0.0),
            (10, 4, 0.0),
            (12, 2, 50.0),
            (14, 0, 100.0),
            (15, 0, 100.0),
        ] {
            segment.current = current;
            assert_eq!(segment.remaining_bytes(), remaining);
            assert_eq!(segment.progress_pct(), progress);
        }
    }

    #[test]
    fn empty_and_single_byte_ranges() {
        let empty = Segment::new(2, 1);
        assert_eq!(empty.total_bytes(), 0);
        assert_eq!(empty.remaining_bytes(), 0);
        assert_eq!(empty.progress_pct(), 100.0);

        let single = Segment::new(u64::MAX, u64::MAX);
        assert_eq!(single.total_bytes(), 1);
        assert_eq!(single.remaining_bytes(), 1);
        assert_eq!(single.progress_pct(), 0.0);
    }
}
